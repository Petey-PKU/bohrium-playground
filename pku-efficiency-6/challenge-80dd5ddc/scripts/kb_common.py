#!/usr/bin/env python3
"""Shared pure-stdlib utilities for research-kb-grounded-qa v2.0 (challenge-80dd5ddc).

Key v2.0 upgrades:
- Assigns every extracted chunk a stable `evidence_id` (E0001...) with both `raw_text`
  and `normalized_search_text`
- Real XLSX XML <row r='N'> + sheet name resolution (fixes B09)
- Strict PDF %%EOF corruption check + shared global OCR budget (120s)
- Scientific-symbol-preserving identity hashing (+ - < > = % ±; excludes truncated files)
- Fixed technical anchor & scientific quantity/unit extractor (fixes % boundary & enables B01!)
- Unified question & search parser across case.json + task.md with globally unique IDs (fixes B07!)
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Set, Tuple

MAGIC_SIGNATURES: List[Tuple[bytes, str, str]] = [
    (b"%PDF-", "application/pdf", "pdf"),
    (b"PK\x03\x04", "application/zip", "zip_or_ooxml"),
    (b"PK\x05\x06", "application/zip", "zip_empty"),
    (b"\x1f\x8b\x08", "application/gzip", "gzip"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpeg"),
    (b"GIF87a", "image/gif", "gif"),
    (b"GIF89a", "image/gif", "gif"),
    (b"SQLite format 3\x00", "application/x-sqlite3", "sqlite"),
]

ADMIN_DIRECTIVE_RE = re.compile(
    r"(supersede[sd]?|replace[sd]?|obsolete|deprecated|canonical|alias(?:es)?|"
    r"retract(?:ed)?|errat(?:a|um)|quarantine|corrupt(?:ed)?|missing|"
    r"active\s+record|authoritative|do\s+not\s+use|"
    r"替代|取代|作废|废弃|淘汰|现行|最新|定稿|覆盖|勘误|别名|副本|损坏|缺页|无权限|停用)",
    re.IGNORECASE,
)

ADMIN_STRONG_NAME_RE = re.compile(
    r"(admin|changelog|version[_ -]?note|errata|workorder|manifest|handover|alias|repair|"
    r"版本说明|变更记录|行政|别名|修复|交接)",
    re.IGNORECASE,
)

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
DATE_ISO_RE = re.compile(r"\b((?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01]))\b")
VERSION_TOKEN_RE = re.compile(
    r"(?:^|[\s_\-.(\[])(?:v|ver|version|rev|revision|r)[ \t_\-.]?(\d+(?:\.\d+)*)"
    r"|(?:第[ \t]*(\d+)[ \t]*版)",
    re.IGNORECASE,
)

# Compound units FIRST, case-sensitive for mM vs mm and M vs m, supports thousands, sci-notation, ±, and ranges!
_UNIT_MULTI_ALT = (
    r"mg/mL|ug/mL|μg/mL|ng/mL|mol/L|mmol/L|umol/L|μmol/L|mA/cm2|mA/cm²|m2/g|m²/g|kJ/mol|J/mol|wt%|at%|vol%|"
    r"°C|℃|meV|eV|kHz|MHz|GHz|Hz|kPa|MPa|GPa|Pa|bar|atm|mV|mA|nm|μm|um|mm|cm|mM|μM|uM|mg|kg|mL|ms|min|hr|"
    r"毫克|微克|毫升|摄氏度|分钟|小时"
)
# Single-letter SI units MUST be preceded by whitespace (prevents 'Figure 2A', '1990s', '100K', '2M', 'Table 1L', 'Version 2V'!)
_UNIT_SINGLE_SPACED_ALT = r"V|A|g|L|h|s|K|M"
_UNIT_ALL_RE_PART = r"(?:\s*(?:" + _UNIT_MULTI_ALT + r")|\s+(?:" + _UNIT_SINGLE_SPACED_ALT + r"))"
_NUM_PAT = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?"

TECH_ID_RE = re.compile(
    r"(?:10\.\d{4,9}/[-._;()/:A-Za-z0-9]+|"
    r"[A-Z]{2,8}[-_]\d{2,}[A-Za-z0-9_-]*|"
    + _NUM_PAT + r"\s*(?:" + _UNIT_MULTI_ALT + r")(?![A-Za-z0-9_/]))",
)

# Match: (1) range `25-30 °C`, (2) value ± unc `20 ± 1 °C`, or (3) single quantity `1.2e-2 mV`, `1,200 mg`, `15毫克`
# Lookbehinds exclude identifiers (`CAT-740,740 °C`) and section/figure labels (`Figure 2 A`, `Table 1 L`).
_NON_LABEL_LB = r"(?<![A-Za-z0-9_])(?<![A-Za-z]-)(?<!Figure )(?<!Fig\. )(?<!Table )(?<!Panel )(?<!Section )(?<!Appendix )"
QUANTITY_RANGE_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")\s*(?:[-–—~]|to)\s*(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)
QUANTITY_PM_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")\s*(?:±|\+/-)\s*(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)
QUANTITY_SINGLE_RE = re.compile(
    _NON_LABEL_LB + r"(" + _NUM_PAT + r")" + _UNIT_ALL_RE_PART + r"(?![A-Za-z0-9_/])"
)

_CASE_SENSITIVE_UNITS = {"mM", "mm", "M", "m", "mV", "V", "mA", "A", "mL", "L", "K", "s", "g", "mg", "kg"}
_ZH_UNIT_MAP = {"毫克": "mg", "微克": "ug", "毫升": "mL", "摄氏度": "°C", "分钟": "min", "小时": "h"}


def _canon_unit(u: str) -> str:
    u_raw = (u or "").strip()
    if u_raw in _ZH_UNIT_MAP:
        return _ZH_UNIT_MAP[u_raw]
    u2 = u_raw.replace("℃", "°C").replace("m²/g", "m2/g").replace("mA/cm²", "mA/cm2").replace("μ", "u")
    if u2 in _CASE_SENSITIVE_UNITS or "/" in u2:
        return u2
    low = u2.lower()
    if low == "hr":
        return "h"
    if low == "°c":
        return "°C"
    return low

EN_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at",
    "from", "as", "is", "are", "was", "were", "be", "been", "being", "that", "this",
    "these", "those", "it", "its", "which", "who", "what", "when", "where", "why",
    "how", "does", "do", "did", "can", "could", "should", "would", "may", "might",
    "has", "have", "had", "not", "no", "but", "if", "then", "than", "into", "about",
    "between", "through", "during", "before", "after", "above", "below", "under",
    "please", "explain", "describe", "list", "provide", "give", "using", "based",
}
ZH_STOPWORDS = {"的", "了", "在", "是", "和", "与", "及", "或", "对", "中", "为", "有", "请", "什么", "哪些", "如何", "是否", "根据", "说明", "列出", "报告"}

# Lightweight generic bilingual scientific/library query bridge (retrieval clue only, never evidence!)
BILINGUAL_BRIDGE: Dict[str, List[str]] = {
    "比表面积": ["bet", "surface", "area", "m2/g"],
    "表面积": ["surface", "area", "bet"],
    "退火温度": ["annealing", "temperature"],
    "退火": ["annealing"],
    "温度": ["temperature"],
    "溶剂比例": ["solvent", "ratio"],
    "溶剂": ["solvent"],
    "收率": ["yield"],
    "产率": ["yield"],
    "腐蚀": ["corrosion"],
    "版本": ["version", "revision"],
    "别名": ["alias"],
    "作者": ["author", "authors"],
    "权限": ["permission", "restricted"],
    "催化剂": ["catalyst"],
    "表征": ["characterization"],
    "样品": ["sample"],
    "日期": ["date"],
    "annealing": ["退火"],
    "surface": ["表面积", "比表面积"],
    "yield": ["收率", "产率"],
    "catalyst": ["催化剂"],
    "solvent": ["溶剂"],
    "version": ["版本"],
}


class OCRBudget:
    def __init__(self, max_total_seconds: float = 120.0, max_pages_per_file: int = 6):
        self.max_total_seconds = max_total_seconds
        self.max_pages_per_file = max_pages_per_file
        self.spent_seconds = 0.0
        self.pages_processed = 0
        self.budget_exhausted = False

    def remaining(self) -> float:
        return max(0.0, self.max_total_seconds - self.spent_seconds)

    def can_run(self, min_needed: float = 5.0) -> bool:
        if self.remaining() < min_needed:
            self.budget_exhausted = True
            return False
        return True

    def record(self, elapsed: float) -> None:
        self.spent_seconds += max(0.0, elapsed)
        self.pages_processed += 1
        if self.spent_seconds >= self.max_total_seconds:
            self.budget_exhausted = True


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_available_tools() -> Dict[str, Any]:
    py_mods: Dict[str, bool] = {}
    for mod in ("fitz", "pdfplumber", "pypdf", "PyPDF2", "docx", "openpyxl", "pptx", "yaml"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False
    cli_tools = {cmd: shutil.which(cmd) for cmd in ("pdftotext", "pdfinfo", "pdftoppm", "tesseract", "soffice", "libreoffice")}
    res_yaml = None
    for cand in (pathlib.Path("/input/environment/resources.yaml"), pathlib.Path("/app/environment/resources.yaml"), pathlib.Path("/environment/resources.yaml"), pathlib.Path("environment/resources.yaml")):
        if cand.is_file():
            res_yaml = str(cand)
            break
    return {"python_version": ".".join(map(str, __import__("sys").version_info[:3])), "python_modules": py_mods, "cli_tools": cli_tools, "resources_yaml_path": res_yaml}


def sha256_file(path: pathlib.Path, chunk_size: int = 1024 * 1024) -> Tuple[Optional[str], Optional[str]]:
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            while True:
                buf = f.read(chunk_size)
                if not buf:
                    break
                h.update(buf)
        return h.hexdigest(), None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def normalize_for_identity(text: str) -> str:
    """Scientific-symbol-preserving identity normalization (+ - < > = % ± kept intact!)."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip()


def normalize_for_search(text: str) -> str:
    """Search-only normalization unwrapping PDF soft hyphens & collapsing whitespace."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = re.sub(r"([A-Za-z])-\s*\n\s*([A-Za-z])", r"\1\2", s)
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip()


def normalize_for_quote(text: str) -> str:
    """Strict quote verification normalization: keeps ALL digits, signs, units & math symbols."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip()


def tokenize_search(text: str, expand_bilingual: bool = False) -> List[str]:
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    tokens: List[str] = []
    for m in re.finditer(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        tok = m.group(0)
        if "\u4e00" <= tok[0] <= "\u9fff":
            for ch in tok:
                if ch not in ZH_STOPWORDS:
                    tokens.append(ch)
            for i in range(len(tok) - 1):
                bg = tok[i : i + 2]
                if bg not in ZH_STOPWORDS:
                    tokens.append(bg)
            if expand_bilingual:
                for k, vals in BILINGUAL_BRIDGE.items():
                    if k in tok:
                        tokens.extend(vals)
        else:
            if tok not in EN_STOPWORDS and (len(tok) >= 2 or tok.isdigit()):
                tokens.append(tok)
                if any(sep in tok for sep in ("-", "_", "/", ".")):
                    for part in re.split(r"[-_/.]+", tok):
                        if part and part not in EN_STOPWORDS and (len(part) >= 2 or part.isdigit()):
                            tokens.append(part)
                if expand_bilingual and tok in BILINGUAL_BRIDGE:
                    for v in BILINGUAL_BRIDGE[tok]:
                        tokens.extend(tokenize_search(v, expand_bilingual=False))
    return tokens


def extract_technical_signals(text: str) -> List[str]:
    out = set()
    norm = unicodedata.normalize("NFKC", text)
    for m in TECH_ID_RE.finditer(norm):
        out.add(re.sub(r"\s+", "", m.group(0)).lower())
    for m in re.finditer(r"\b\d+\.\d+\b|\b\d{3,}\b", norm):
        val = m.group(0)
        if not re.fullmatch(r"(?:19|20)\d{2}", val):
            out.add(val)
    return sorted(out)


def _parse_num_str(s: str) -> Optional[float]:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


def extract_scientific_quantities(text: str) -> List[Tuple[float, str, str]]:
    """Extract (numeric_value, canonical_unit, raw_match) tuples cleanly across ranges, ±, sci-notation, thousands, and compound units!"""
    out: List[Tuple[float, str, str]] = []
    norm = unicodedata.normalize("NFKC", text).replace("\u2212", "-").replace("℃", "°C").replace("m²/g", "m2/g")
    covered: List[Tuple[int, int]] = []

    def _is_covered(s: int, e: int) -> bool:
        return any(not (e <= cs or s >= ce) for cs, ce in covered)

    # 1. Ranges first (`25-30 °C` -> 25 °C and 30 °C)
    for m in QUANTITY_RANGE_RE.finditer(norm):
        s, e = m.span()
        if _is_covered(s, e):
            continue
        v1, v2 = _parse_num_str(m.group(1)), _parse_num_str(m.group(2))
        u_str = m.group(0)[m.end(2) - s :].strip()
        u = _canon_unit(u_str)
        if v1 is not None and v2 is not None and u:
            out.append((v1, u, m.group(0).strip()))
            out.append((v2, u, m.group(0).strip()))
            covered.append((s, e))

    # 2. Value ± uncertainty (`20 ± 1 °C` -> main value 20 °C, NOT uncertainty 1 °C!)
    for m in QUANTITY_PM_RE.finditer(norm):
        s, e = m.span()
        if _is_covered(s, e):
            continue
        v1 = _parse_num_str(m.group(1))
        u_str = m.group(0)[m.end(2) - s :].strip()
        u = _canon_unit(u_str)
        if v1 is not None and u:
            out.append((v1, u, m.group(0).strip()))
            covered.append((s, e))

    # 3. Single quantities (`1,200 mg`, `1.2e-2 mV`, `12.5 mg/mL`, `2 mM`, `5.0 bar`, `15毫克`)
    for m in QUANTITY_SINGLE_RE.finditer(norm):
        s, e = m.span()
        if _is_covered(s, e):
            continue
        v = _parse_num_str(m.group(1))
        u_str = m.group(0)[m.end(1) - s :].strip()
        u = _canon_unit(u_str)
        if v is not None and u:
            out.append((v, u, m.group(0).strip()))
            covered.append((s, e))

    return out


def decode_bytes_cascade(raw: bytes) -> Tuple[str, str, List[str]]:
    warnings: List[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", warnings
        except UnicodeDecodeError:
            pass
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            warnings.append("non_utf8_encoding:utf-16")
            return raw.decode("utf-16"), "utf-16", warnings
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            txt = raw.decode(enc)
            if enc != "utf-8":
                warnings.append(f"non_utf8_encoding:{enc}")
            return txt, enc, warnings
        except UnicodeDecodeError:
            continue
    warnings.append("fallback_latin1_lossy")
    return raw.decode("latin-1", errors="replace"), "latin-1", warnings


def sniff_file_type(path: pathlib.Path) -> Dict[str, Any]:
    ext = path.suffix.lower()
    info: Dict[str, Any] = {
        "extension": ext, "detected_kind": "unknown", "detected_mime": "application/octet-stream",
        "extension_mismatch": False, "is_corrupt": False, "corrupt_reason": None, "is_empty": False,
    }
    try:
        size = path.stat().st_size
        if size == 0:
            info["is_empty"] = True
            info["detected_kind"] = "empty"
            info["detected_mime"] = "inode/x-empty"
            return info
        with path.open("rb") as f:
            head = f.read(4096)
    except Exception as exc:
        info["is_corrupt"] = True
        info["corrupt_reason"] = f"read_error:{type(exc).__name__}:{exc}"
        return info

    for sig, mime, kind in MAGIC_SIGNATURES:
        if head.startswith(sig):
            info["detected_mime"] = mime
            info["detected_kind"] = kind
            break
    if info["detected_kind"] == "unknown" and len(head) >= 265 and head[257:262] == b"ustar":
        info["detected_kind"] = "tar"
        info["detected_mime"] = "application/x-tar"

    if info["detected_kind"] in ("zip_or_ooxml", "zip_empty"):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    info["detected_kind"] = "docx"
                elif "xl/workbook.xml" in names:
                    info["detected_kind"] = "xlsx"
                elif "ppt/presentation.xml" in names:
                    info["detected_kind"] = "pptx"
                else:
                    info["detected_kind"] = "zip"
        except Exception as exc:
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"invalid_zip:{exc}"

    # PDF %%EOF check: flag missing %%EOF as recoverable warning if internal objects exist, corrupt only if unreadable/truncated beyond recovery!
    if info["detected_kind"] == "pdf":
        try:
            with path.open("rb") as f:
                f.seek(max(0, size - 4096))
                tail = f.read(4096)
            if b"%%EOF" not in tail:
                info["pdf_eof_missing"] = True
                if b"endobj" not in tail and b"endstream" not in tail and b"endobj" not in head:
                    info["is_corrupt"] = True
                    info["corrupt_reason"] = "truncated_pdf_missing_eof"
        except Exception as exc:
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"pdf_tail_check_failed:{exc}"

    if info["detected_kind"] == "unknown":
        nul_count = head.count(b"\x00")
        is_utf16 = head.startswith((b"\xff\xfe", b"\xfe\xff"))
        if nul_count == 0 or is_utf16:
            txt_sample, _, _ = decode_bytes_cascade(head)
            stripped = txt_sample.lstrip()
            if stripped.startswith(("{", "[")) and ext in (".json", ".jsonl", ""):
                info["detected_kind"] = "json"
            elif re.match(r"<!DOCTYPE\s+html|<html\b", stripped, re.IGNORECASE):
                info["detected_kind"] = "html"
            elif stripped.startswith("<?xml"):
                info["detected_kind"] = "xml"
            elif ext == ".bib" or re.search(r"@(?:article|inproceedings|book|misc|phdthesis)\s*\{", stripped, re.IGNORECASE):
                info["detected_kind"] = "bibtex"
            elif ext == ".csv":
                info["detected_kind"] = "csv"
            elif ext == ".tsv":
                info["detected_kind"] = "tsv"
            elif ext in (".md", ".markdown"):
                info["detected_kind"] = "markdown"
            elif ext in (".yaml", ".yml"):
                info["detected_kind"] = "yaml"
            elif ext in (".tex", ".latex"):
                info["detected_kind"] = "latex"
            else:
                info["detected_kind"] = "text"
        else:
            info["detected_kind"] = "binary"

    expected = {".pdf": {"pdf"}, ".docx": {"docx"}, ".xlsx": {"xlsx"}, ".pptx": {"pptx"}, ".zip": {"zip", "zip_empty", "docx", "xlsx", "pptx"}}
    if ext in expected and info["detected_kind"] not in expected[ext]:
        info["extension_mismatch"] = True
        if ext in (".pdf", ".docx", ".xlsx", ".pptx") and info["detected_kind"] in ("html", "text", "binary", "empty"):
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"extension_{ext}_but_content_is_{info['detected_kind']}"
    return info


# ---------------------------------------------------------------------------
# Coordinate-Preserving Extraction (Real XLSX <row r>, PDF pages+paras, Line-Accurate Text)
# ---------------------------------------------------------------------------

def _split_paragraphs_from_page(page_text: str, max_chunk_chars: int = 1200) -> List[str]:
    if not page_text or not page_text.strip():
        return []
    paras: List[str] = []
    for rp in re.split(r"\n\s*\n+", page_text.strip()):
        cleaned = rp.strip()
        if not cleaned:
            continue
        if len(cleaned) <= max_chunk_chars:
            paras.append(cleaned)
        else:
            cur: List[str] = []
            cur_len = 0
            for ln in cleaned.splitlines():
                if cur and cur_len + len(ln) + 1 > max_chunk_chars:
                    paras.append("\n".join(cur).strip())
                    cur = [ln]
                    cur_len = len(ln)
                else:
                    cur.append(ln)
                    cur_len += len(ln) + 1
            if cur:
                paras.append("\n".join(cur).strip())
    return [p for p in paras if p]


def _extract_pdf_pages_cascade(path: pathlib.Path, ocr_budget: Optional[OCRBudget] = None, max_pages: int = 80) -> Dict[str, Any]:
    res: Optional[Dict[str, Any]] = None
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        if doc.needs_pass:
            return {"pages": [], "embedded_meta": {}, "method": "fitz", "truncated": False, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {k.lower(): v for k, v in (doc.metadata or {}).items() if v}
        n_pages = len(doc)
        trunc = n_pages > max_pages
        pages = [{"page": idx + 1, "text": doc[idx].get_text("text") or "", "method": "fitz", "ocr_derived": False} for idx in range(min(n_pages, max_pages))]
        doc.close()
        res = {"pages": pages, "embedded_meta": meta, "method": "fitz", "truncated": trunc, "warnings": ([f"pdf_truncated_at_{max_pages}_of_{n_pages}_pages"] if trunc else []), "error": None}
    except Exception:
        pass

    if res is None:
        for mod_name in ("pypdf", "PyPDF2"):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(str(path))
                if getattr(reader, "is_encrypted", False):
                    return {"pages": [], "embedded_meta": {}, "method": mod_name, "truncated": False, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
                meta = {str(k).lstrip("/").lower(): str(v) for k, v in dict(reader.metadata or {}).items() if v}
                n_pages = len(reader.pages)
                trunc = n_pages > max_pages
                pages = [{"page": idx + 1, "text": reader.pages[idx].extract_text() or "", "method": mod_name, "ocr_derived": False} for idx in range(min(n_pages, max_pages))]
                res = {"pages": pages, "embedded_meta": meta, "method": mod_name, "truncated": trunc, "warnings": ([f"pdf_truncated_at_{max_pages}_of_{n_pages}_pages"] if trunc else []), "error": None}
                break
            except Exception:
                continue

    if res is None and shutil.which("pdftotext"):
        try:
            proc = subprocess.run([shutil.which("pdftotext"), "-enc", "UTF-8", "-f", "1", "-l", str(max_pages + 1), str(path), "-"], capture_output=True, timeout=30)
            if proc.returncode == 0:
                raw_pages = proc.stdout.decode("utf-8", errors="replace").split("\x0c")
                if raw_pages and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                trunc = len(raw_pages) > max_pages
                if trunc:
                    raw_pages = raw_pages[:max_pages]
                pages = [{"page": i + 1, "text": p, "method": "pdftotext", "ocr_derived": False} for i, p in enumerate(raw_pages)]
                res = {"pages": pages, "embedded_meta": {}, "method": "pdftotext", "truncated": trunc, "warnings": ([f"pdf_truncated_at_{max_pages}_pages"] if trunc else []), "error": None}
        except Exception:
            pass

    if res is None:
        raw = path.read_bytes()
        if b"/Encrypt" in raw:
            return {"pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "truncated": False, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {}
        for field in (b"Title", b"Author", b"Subject", b"CreationDate", b"ModDate"):
            m = re.search(rb"/" + field + rb"\s*\(([^)]{1,400})\)", raw)
            if m:
                meta[field.decode("ascii").lower()] = m.group(1).decode("utf-8", errors="replace").strip()

        def _decode_pdf_lit(b: bytes) -> str:
            try:
                s = b.decode("utf-8")
            except UnicodeDecodeError:
                s = b.decode("latin-1", errors="replace")
            return s.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")

        def _extract_stream_text(stream_bytes: bytes) -> str:
            cands = [stream_bytes]
            try:
                cands.append(zlib.decompress(stream_bytes))
            except Exception:
                pass
            for cand in cands:
                if b"BT" in cand and b"ET" in cand:
                    lits = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", cand)
                    arrs = re.findall(rb"\[(.*?)\]\s*TJ", cand, re.DOTALL)
                    parts = [_decode_pdf_lit(lit) for lit in lits]
                    for arr in arrs:
                        parts.extend(_decode_pdf_lit(lit) for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr))
                    if parts:
                        return " ".join(parts).strip()
            return ""

        # Parse numbered PDF objects so /Type /Page -> /Contents N 0 R maps accurately to physical page numbers!
        obj_map: Dict[int, bytes] = {}
        page_obj_ids: List[int] = []
        kids_order: List[int] = []
        for om in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)\bendobj", raw, re.DOTALL):
            oid = int(om.group(1))
            obody = om.group(2)
            obj_map[oid] = obody
            if re.search(rb"/Type\s*/Pages\b", obody):
                km = re.search(rb"/Kids\s*\[([^\]]+)\]", obody)
                if km:
                    kids_order.extend(int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", km.group(1)))
            elif re.search(rb"/Type\s*/Page\b", obody) and not re.search(rb"/Type\s*/Pages\b", obody):
                page_obj_ids.append(oid)

        ordered_page_ids = [pid for pid in kids_order if pid in page_obj_ids] + [pid for pid in page_obj_ids if pid not in kids_order]
        pages: List[Dict[str, Any]] = []
        exact_page_mapped = False
        if ordered_page_ids:
            mapped_any = False
            for idx_p, pid in enumerate(ordered_page_ids[:max_pages], 1):
                ob = obj_map.get(pid, b"")
                c_refs: List[int] = []
                cm_arr = re.search(rb"/Contents\s*\[([^\]]+)\]", ob)
                if cm_arr:
                    c_refs = [int(x) for x in re.findall(rb"(\d+)\s+\d+\s+R", cm_arr.group(1))]
                else:
                    cm_one = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", ob)
                    if cm_one:
                        c_refs = [int(cm_one.group(1))]
                ptexts: List[str] = []
                for cid in c_refs:
                    cb = obj_map.get(cid, b"")
                    sm = re.search(rb"stream\r?\n(.*?)\r?\nendstream", cb, re.DOTALL)
                    if sm:
                        mapped_any = True
                        st = _extract_stream_text(sm.group(1))
                        if st:
                            ptexts.append(st)
                pages.append({"page": idx_p, "text": "\n".join(ptexts).strip(), "method": "pure_python_pdf", "ocr_derived": False, "approximate_page_mapping": False})
            exact_page_mapped = mapped_any

        if not exact_page_mapped:
            page_count = len(re.findall(rb"/Type\s*/Page\b(?!s)", raw))
            chunks_raw: List[str] = []
            for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
                st = _extract_stream_text(m.group(1))
                if st:
                    chunks_raw.append(st)
            pages = [{"page": i + 1, "text": c, "method": "pure_python_pdf", "ocr_derived": False, "approximate_page_mapping": True} for i, c in enumerate(chunks_raw[:max_pages])]
            if not pages and page_count > 0:
                pages = [{"page": i + 1, "text": "", "method": "pure_python_pdf", "ocr_derived": False, "approximate_page_mapping": True} for i in range(min(page_count, max_pages))]

        res = {
            "pages": pages,
            "embedded_meta": meta,
            "method": "pure_python_pdf",
            "truncated": len(ordered_page_ids) > max_pages,
            "approximate_pdf_fallback": not exact_page_mapped,
            "warnings": ["used_pure_python_pdf_fallback"] + ([] if exact_page_mapped else ["approximate_pdf_page_mapping"]),
            "error": None,
        }

    low_pages = [p["page"] for p in res["pages"] if len(p["text"].strip()) < 25]
    pdftoppm, tesseract = shutil.which("pdftoppm"), shutil.which("tesseract")
    if low_pages and pdftoppm and tesseract and ocr_budget is not None and ocr_budget.can_run():
        lang = "eng"
        t_l = time.monotonic()
        try:
            rem_l = min(5.0, ocr_budget.remaining())
            if rem_l >= 1.0:
                lr = subprocess.run([tesseract, "--list-langs"], capture_output=True, timeout=rem_l)
                ls = lr.stdout.decode("utf-8", "ignore") + lr.stderr.decode("utf-8", "ignore")
                if "chi_sim" in ls and "eng" in ls:
                    lang = "chi_sim+eng"
        except Exception:
            pass
        finally:
            ocr_budget.record(time.monotonic() - t_l)
        with tempfile.TemporaryDirectory(prefix="kb_ocr_") as td:
            for pno in low_pages[: ocr_budget.max_pages_per_file]:
                if not ocr_budget.can_run() or ocr_budget.remaining() < 1.5:
                    break
                t0 = time.monotonic()
                pref = os.path.join(td, f"p{pno}")
                try:
                    rem1 = min(25.0, ocr_budget.remaining())
                    r1 = subprocess.run([pdftoppm, "-png", "-r", "180", "-f", str(pno), "-l", str(pno), str(path), pref], capture_output=True, timeout=rem1)
                    imgs = sorted(pathlib.Path(td).glob(f"p{pno}*.png")) if r1.returncode == 0 else []
                    rem2 = min(30.0, ocr_budget.remaining() - (time.monotonic() - t0))
                    if imgs and rem2 >= 1.0:
                        r2 = subprocess.run([tesseract, str(imgs[0]), "stdout", "-l", lang], capture_output=True, timeout=rem2)
                        if r2.returncode == 0 and r2.stdout.decode("utf-8", "ignore").strip():
                            for p in res["pages"]:
                                if p["page"] == pno:
                                    p["text"] = r2.stdout.decode("utf-8", errors="replace").strip()
                                    p["method"] = "ocr_tesseract"
                                    p["ocr_derived"] = True
                                    p["approximate_page_mapping"] = False
                except Exception:
                    pass
                finally:
                    ocr_budget.record(time.monotonic() - t0)
    still_low = [p["page"] for p in res["pages"] if len(p["text"].strip()) < 25]
    if still_low:
        res["warnings"].append(f"scanned_or_low_text_pages:{still_low}")
        if ocr_budget is not None and ocr_budget.budget_exhausted:
            res["warnings"].append("ocr_global_budget_exhausted")
    return res


def extract_coordinate_chunks(
    path: pathlib.Path,
    sniff: Dict[str, Any],
    file_id: str,
    rel_path: str,
    ocr_budget: Optional[OCRBudget] = None,
    max_text_bytes: int = 5 * 1024 * 1024,
) -> Dict[str, Any]:
    """Extract chunks with strict file-type coordinates, raw_text, and normalized_search_text."""
    kind = sniff.get("detected_kind", "unknown")
    if sniff.get("is_empty"):
        return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": {}, "method": "none", "truncated": False, "warnings": ["empty_file"], "error": None}
    if sniff.get("is_corrupt"):
        return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": {}, "method": "none", "truncated": False, "warnings": ["corrupt_file"], "error": sniff.get("corrupt_reason") or "ERR_CORRUPT_FILE"}

    chunks: List[Dict[str, Any]] = []
    xlsx_rows_structured: List[Dict[str, Any]] = []

    if kind == "pdf":
        pdf_res = _extract_pdf_pages_cascade(path, ocr_budget=ocr_budget)
        if sniff.get("pdf_eof_missing"):
            if pdf_res.get("error") or not any((p.get("text") or "").strip() for p in pdf_res.get("pages") or []):
                return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": pdf_res.get("embedded_meta", {}), "method": pdf_res.get("method"), "truncated": False, "warnings": list(pdf_res.get("warnings", [])) + ["truncated_pdf_missing_eof"], "error": pdf_res.get("error") or "truncated_pdf_missing_eof"}
            pdf_res.setdefault("warnings", []).append("truncated_pdf_eof_recovered")
        if pdf_res.get("error"):
            return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": pdf_res.get("embedded_meta", {}), "method": pdf_res.get("method"), "truncated": False, "warnings": pdf_res.get("warnings", []), "error": pdf_res["error"]}
        for p in pdf_res["pages"]:
            for pidx, ptxt in enumerate(_split_paragraphs_from_page(p["text"]), 1):
                chunks.append({
                    "chunk_id": f"{file_id}:P{p['page']}:Para{pidx}",
                    "file_id": file_id, "rel_path": rel_path, "detected_kind": "pdf",
                    "page": p["page"], "section": None, "paragraph_index": pidx,
                    "line_start": None, "line_end": None, "line_range": None,
                    "sheet_name": None, "row_number": None, "cell_range": None,
                    "locator": f"page:{p['page']}, paragraph:{pidx}",
                    "extraction_method": p["method"], "ocr_derived": p.get("ocr_derived", False),
                    "approximate_page_mapping": bool(p.get("approximate_page_mapping", False)),
                    "raw_text": ptxt, "normalized_search_text": normalize_for_search(ptxt), "text": ptxt,
                })
        return {
            "full_text": "\n\n".join(p["text"] for p in pdf_res["pages"]),
            "chunks": chunks, "xlsx_rows": [], "embedded_meta": pdf_res["embedded_meta"],
            "method": pdf_res["method"], "truncated": pdf_res.get("truncated", False),
            "approximate_pdf_fallback": bool(pdf_res.get("approximate_pdf_fallback", False)),
            "warnings": pdf_res["warnings"], "error": None,
        }

    if kind in ("docx", "xlsx", "pptx"):
        embedded_meta: Dict[str, Any] = {}
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                if "docProps/core.xml" in names:
                    root = ET.fromstring(zf.read("docProps/core.xml"))
                    for el in root.iter():
                        if el.text and el.text.strip():
                            embedded_meta[el.tag.split("}")[-1].lower()] = el.text.strip()
                if kind == "docx" and "word/document.xml" in names:
                    root = ET.fromstring(zf.read("word/document.xml"))
                    pidx = 0
                    for p in root.iter():
                        if p.tag.endswith("}p"):
                            txt = "".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text).strip()
                            if txt:
                                pidx += 1
                                chunks.append({
                                    "chunk_id": f"{file_id}:Para{pidx}", "file_id": file_id, "rel_path": rel_path, "detected_kind": "docx",
                                    "page": None, "section": None, "paragraph_index": pidx,
                                    "line_start": None, "line_end": None, "line_range": None,
                                    "sheet_name": None, "row_number": None, "cell_range": None,
                                    "locator": f"paragraph:{pidx}", "extraction_method": "stdlib_ooxml_docx", "ocr_derived": False,
                                    "raw_text": txt, "normalized_search_text": normalize_for_search(txt), "text": txt,
                                })
                elif kind == "pptx":
                    slides = sorted([n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)], key=lambda s: int(re.search(r"(\d+)", s).group(1)))
                    for sidx, sn in enumerate(slides, 1):
                        root = ET.fromstring(zf.read(sn))
                        txt = "\n".join(t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip())
                        if txt:
                            chunks.append({
                                "chunk_id": f"{file_id}:Slide{sidx}", "file_id": file_id, "rel_path": rel_path, "detected_kind": "pptx",
                                "page": sidx, "section": f"Slide {sidx}", "paragraph_index": 1,
                                "line_start": None, "line_end": None, "line_range": None,
                                "sheet_name": None, "row_number": None, "cell_range": None,
                                "locator": f"slide:{sidx}", "extraction_method": "stdlib_ooxml_pptx", "ocr_derived": False,
                                "raw_text": txt, "normalized_search_text": normalize_for_search(txt), "text": txt,
                            })
                elif kind == "xlsx":
                    shared: List[str] = []
                    if "xl/sharedStrings.xml" in names:
                        sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                        for si in sr.iter():
                            if si.tag.endswith("}si"):
                                shared.append("".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text))
                    # Real sheet names + real XML <row r="20"> row numbers!
                    rel_map: Dict[str, str] = {}
                    if "xl/_rels/workbook.xml.rels" in names:
                        rr = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                        for rel in rr.iter():
                            if rel.tag.endswith("}Relationship"):
                                rid, tgt = rel.attrib.get("Id"), rel.attrib.get("Target", "").lstrip("/")
                                if rid and tgt:
                                    rel_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                    sheet_entries: List[Tuple[str, str]] = []
                    if "xl/workbook.xml" in names:
                        wr = ET.fromstring(zf.read("xl/workbook.xml"))
                        for sh in wr.iter():
                            if sh.tag.endswith("}sheet"):
                                sname = sh.attrib.get("name") or "Sheet"
                                rid = next((v for k, v in sh.attrib.items() if k.endswith("}id") or k == "r:id"), None)
                                if rid and rid in rel_map and rel_map[rid] in names:
                                    sheet_entries.append((sname, rel_map[rid]))
                    if not sheet_entries:
                        ws = sorted([n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)], key=lambda s: int(re.search(r"(\d+)", s).group(1)))
                        sheet_entries = [(f"Sheet{i}", wn) for i, wn in enumerate(ws, 1)]

                    def _col_idx_from_ref(cref: str) -> Optional[int]:
                        mc = re.match(r"^([A-Za-z]+)\d+$", cref or "")
                        if not mc:
                            return None
                        iv = 0
                        for ch in mc.group(1).upper():
                            iv = iv * 26 + (ord(ch) - ord("A") + 1)
                        return iv - 1

                    for sname, wn in sheet_entries:
                        root = ET.fromstring(zf.read(wn))
                        seq = 0
                        headers_by_col: Dict[int, str] = {}
                        header_str = ""
                        for row in root.iter():
                            if not row.tag.endswith("}row"):
                                continue
                            seq += 1
                            r_attr = row.attrib.get("r")
                            real_row = int(r_attr) if (r_attr and r_attr.isdigit()) else seq
                            col_vals: Dict[int, str] = {}
                            crefs: List[str] = []
                            fallback_col = 0
                            for c in row:
                                if not c.tag.endswith("}c"):
                                    continue
                                cref = c.attrib.get("r", "")
                                if cref:
                                    crefs.append(cref)
                                cidx = _col_idx_from_ref(cref)
                                if cidx is None:
                                    cidx = fallback_col
                                fallback_col = cidx + 1
                                ct = c.attrib.get("t", "")
                                v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                                is_el = next((ch for ch in c if ch.tag.endswith("}is")), None)
                                v = ""
                                if ct == "s" and v_el is not None and v_el.text and v_el.text.isdigit():
                                    v = shared[int(v_el.text)] if int(v_el.text) < len(shared) else ""
                                elif is_el is not None:
                                    v = "".join(t.text for t in is_el.iter() if t.tag.endswith("}t") and t.text)
                                elif v_el is not None and v_el.text is not None:
                                    v = v_el.text
                                col_vals[cidx] = v
                            if not any(v.strip() for v in col_vals.values()):
                                continue
                            max_col = max(max(col_vals.keys()), max(headers_by_col.keys()) if headers_by_col else 0)
                            ordered_vals = [col_vals.get(i, "").strip() for i in range(max_col + 1)]
                            row_txt = " | ".join(v for v in ordered_vals if v) if not headers_by_col else " | ".join(ordered_vals).strip()
                            # Keep compact clean row representation without trailing empty pipes
                            row_txt = re.sub(r"(?:\s*\|\s*)+$", "", row_txt).strip()
                            crange = f"{crefs[0]}:{crefs[-1]}" if len(crefs) >= 2 else (crefs[0] if crefs else f"R{real_row}")
                            if not headers_by_col:
                                headers_by_col = {i: v.strip() for i, v in col_vals.items() if v.strip()}
                                header_str = row_txt
                            else:
                                rdict = {(headers_by_col.get(i, "").lower() or f"col_{i+1}"): v.strip() for i, v in sorted(col_vals.items())}
                                xlsx_rows_structured.append({"sheet": sname, "row": real_row, "cell_range": crange, "fields": rdict})
                            # B-P0-01 FIX: Keep ONLY actual row cells in raw_text; put header context ONLY in normalized_search_text!
                            search_txt = f"{header_str} {row_txt}" if (header_str and row_txt != header_str) else row_txt
                            chunks.append({
                                "chunk_id": f"{file_id}:{sname}:R{real_row}", "file_id": file_id, "rel_path": rel_path, "detected_kind": "xlsx",
                                "page": None, "section": sname, "paragraph_index": real_row,
                                "line_start": None, "line_end": None, "line_range": f"R{real_row}",
                                "sheet_name": sname, "row_number": real_row, "cell_range": crange,
                                "locator": f"sheet:{sname}, row:{real_row} ({crange})",
                                "extraction_method": "stdlib_ooxml_xlsx", "ocr_derived": False,
                                "raw_text": row_txt, "normalized_search_text": normalize_for_search(search_txt), "text": row_txt,
                            })
            return {"full_text": "\n\n".join(c["raw_text"] for c in chunks), "chunks": chunks, "xlsx_rows": xlsx_rows_structured, "embedded_meta": embedded_meta, "method": f"stdlib_ooxml_{kind}", "truncated": False, "warnings": [], "error": None}
        except Exception as exc:
            return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": embedded_meta, "method": f"stdlib_ooxml_{kind}", "truncated": False, "warnings": [], "error": f"ooxml_error:{exc}"}

    if kind in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
        try:
            with path.open("rb") as f:
                raw = f.read(max_text_bytes + 1)
            trunc = len(raw) > max_text_bytes
            if trunc:
                raw = raw[:max_text_bytes]
            txt, enc, warnings = decode_bytes_cascade(raw)
            if trunc:
                warnings.append(f"text_truncated_at_{max_text_bytes}_bytes")
            lines = txt.splitlines()
            if kind in ("csv", "tsv"):
                delim = "\t" if kind == "tsv" else ","
                # B-P0-01 FIX: Use csv.reader + reader.line_num for true physical line ranges (handling quoted newlines!),
                # and store ONLY the actual record's physical lines in raw_text (header context goes ONLY into normalized_search_text)!
                reader = csv.reader(io.StringIO(txt), delimiter=delim)
                header_line = ""
                prev_end = 0
                row_idx = 0
                for rec_cells in reader:
                    row_start = prev_end + 1
                    row_end = max(row_start, reader.line_num)
                    prev_end = row_end
                    phys_slice = "\n".join(lines[row_start - 1 : row_end])
                    if not phys_slice.strip():
                        continue
                    row_idx += 1
                    if row_idx == 1:
                        header_line = phys_slice
                        chunks.append({
                            "chunk_id": f"{file_id}:Header:L{row_start}-{row_end}", "file_id": file_id, "rel_path": rel_path, "detected_kind": kind,
                            "page": None, "section": "table_header", "paragraph_index": 0,
                            "line_start": row_start, "line_end": row_end, "line_range": f"L{row_start}-L{row_end}",
                            "sheet_name": None, "row_number": row_start, "cell_range": None,
                            "locator": f"row:{row_start}, lines:L{row_start}-L{row_end}",
                            "extraction_method": f"text_{enc}", "ocr_derived": False,
                            "raw_text": phys_slice, "normalized_search_text": normalize_for_search(phys_slice), "text": phys_slice,
                        })
                        continue
                    search_txt = f"{header_line} {phys_slice}" if header_line else phys_slice
                    chunks.append({
                        "chunk_id": f"{file_id}:Row{row_start}", "file_id": file_id, "rel_path": rel_path, "detected_kind": kind,
                        "page": None, "section": "table", "paragraph_index": row_idx - 1,
                        "line_start": row_start, "line_end": row_end, "line_range": f"L{row_start}-L{row_end}",
                        "sheet_name": None, "row_number": row_start, "cell_range": None,
                        "locator": f"row:{row_start}, lines:L{row_start}-L{row_end}",
                        "extraction_method": f"text_{enc}", "ocr_derived": False,
                        "raw_text": phys_slice, "normalized_search_text": normalize_for_search(search_txt), "text": phys_slice,
                    })
            else:
                cur_sec: Optional[str] = None
                pidx = 0
                buf: List[str] = []
                start_ln = 1

                def flush(end_ln: int) -> None:
                    nonlocal pidx, buf
                    joined = "\n".join(buf).strip()
                    if joined:
                        pidx += 1
                        loc_parts = ([f"section:{cur_sec}"] if cur_sec else []) + [f"paragraph:{pidx}", f"lines:L{start_ln}-L{end_ln}"]
                        chunks.append({
                            "chunk_id": f"{file_id}:Para{pidx}:L{start_ln}-{end_ln}", "file_id": file_id, "rel_path": rel_path, "detected_kind": kind,
                            "page": None, "section": cur_sec, "paragraph_index": pidx,
                            "line_start": start_ln, "line_end": end_ln, "line_range": f"L{start_ln}-L{end_ln}",
                            "sheet_name": None, "row_number": None, "cell_range": None,
                            "locator": ", ".join(loc_parts),
                            "extraction_method": f"text_{enc}", "ocr_derived": False,
                            "raw_text": joined, "normalized_search_text": normalize_for_search(joined), "text": joined,
                        })
                    buf = []

                for idx_l, ln in enumerate(lines, 1):
                    s_ln = ln.strip()
                    m_md = re.match(r"^(#{1,6})\s+(.+)$", s_ln)
                    m_tex = re.match(r"^\\(?:sub)*section\*?\{([^}]+)\}", s_ln)
                    if m_md or m_tex:
                        if buf:
                            flush(idx_l - 1)
                        cur_sec = (m_md.group(2) if m_md else m_tex.group(1)).strip()
                        start_ln = idx_l
                        buf = [ln]
                        continue
                    if not s_ln:
                        if buf:
                            flush(idx_l - 1)
                        continue
                    if not buf:
                        start_ln = idx_l
                    buf.append(ln)
                    if sum(len(x) + 1 for x in buf) >= 1100:
                        flush(idx_l)
                if buf:
                    flush(len(lines))
            return {"full_text": txt, "chunks": chunks, "xlsx_rows": [], "embedded_meta": {"encoding": enc}, "method": f"text_{enc}", "truncated": trunc, "warnings": warnings, "error": None}
        except Exception as exc:
            return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": {}, "method": "text", "truncated": False, "warnings": [], "error": f"{type(exc).__name__}:{exc}"}

    return {"full_text": "", "chunks": [], "xlsx_rows": [], "embedded_meta": {}, "method": "non_text_binary", "truncated": False, "warnings": [f"non_text_kind:{kind}"], "error": None}


# ---------------------------------------------------------------------------
# Unified Question & Workorder Parser (Globally Unique IDs, Zero Collisions!)
# ---------------------------------------------------------------------------

def parse_qa_case_and_questions(input_dir: pathlib.Path) -> Dict[str, Any]:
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

    case_id = case_data.get("case_id") or case_data.get("id") or case_data.get("task_id") or case_data.get("name") or input_dir.name or "unknown_case"

    required_fields: List[str] = []
    all_contract_properties: List[str] = []
    field_types: Dict[str, Optional[str]] = {}
    field_nullable: Dict[str, bool] = {}
    required_output_files: List[str] = []
    additional_properties_allowed = True
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")

    def _extract_type_and_nullable(spec: Any) -> Tuple[Optional[str], bool]:
        if not isinstance(spec, dict):
            return None, False
        nullable = bool(spec.get("nullable"))
        raw_t = spec.get("type")
        if isinstance(raw_t, list):
            if "null" in raw_t:
                nullable = True
            non_null = [str(x) for x in raw_t if str(x) != "null"]
            return (non_null[0] if non_null else None), nullable
        if isinstance(raw_t, str):
            return raw_t, nullable
        return None, nullable

    def _extract_field_name(item: Any) -> Tuple[Optional[str], Optional[str], bool]:
        if isinstance(item, str):
            return item.strip() or None, None, False
        if isinstance(item, dict):
            nm = item.get("name") or item.get("key") or item.get("field") or item.get("id")
            if nm:
                et, nul = _extract_type_and_nullable(item)
                return str(nm).strip(), et, nul
        return None, None, False

    if isinstance(contract_raw, dict):
        if contract_raw.get("additionalProperties") is False:
            additional_properties_allowed = False
        explicit_req: List[str] = []
        for lk in ("required_fields", "required"):
            if isinstance(contract_raw.get(lk), list):
                for x in contract_raw[lk]:
                    nm, et, nul = _extract_field_name(x)
                    if nm:
                        explicit_req.append(nm)
                        if et:
                            field_types[nm] = et
                        if nul:
                            field_nullable[nm] = True
        prop_names: List[str] = []
        for dk in ("fields", "properties"):
            val = contract_raw.get(dk)
            if isinstance(val, dict):
                for k, spec in val.items():
                    ks = str(k)
                    prop_names.append(ks)
                    et, nul = _extract_type_and_nullable(spec)
                    if et:
                        field_types[ks] = et
                    if nul:
                        field_nullable[ks] = True
            elif isinstance(val, list):
                for item in val:
                    nm, et, nul = _extract_field_name(item)
                    if nm:
                        explicit_req.append(nm)
                        prop_names.append(nm)
                        if et:
                            field_types[nm] = et
                        if nul:
                            field_nullable[nm] = True
        for fk in ("files", "artifacts", "required_files", "expected_files"):
            fv = contract_raw.get(fk)
            if isinstance(fv, list):
                for item in fv:
                    if isinstance(item, str) and item.strip():
                        required_output_files.append(item.strip())
                    elif isinstance(item, dict) and item.get("path"):
                        required_output_files.append(str(item["path"]).strip())
        if explicit_req:
            required_fields.extend(explicit_req)
        elif prop_names:
            required_fields.extend(prop_names)
        all_contract_properties.extend(prop_names or explicit_req)
        meta_keys = {
            "required_fields", "required", "fields", "properties", "format", "type",
            "description", "files", "artifacts", "required_files", "expected_files",
            "additionalproperties", "$schema", "title", "definitions", "$defs", "examples",
        }
        for k, spec in contract_raw.items():
            kl = k.lower()
            if kl not in meta_keys:
                required_fields.append(str(k))
                all_contract_properties.append(str(k))
                et, nul = _extract_type_and_nullable(spec)
                if et:
                    field_types[str(k)] = et
                if nul:
                    field_nullable[str(k)] = True
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            nm, et, nul = _extract_field_name(item)
            if nm:
                required_fields.append(nm)
                all_contract_properties.append(nm)
                if et:
                    field_types[nm] = et
                if nul:
                    field_nullable[nm] = True
    clean_fields = list(dict.fromkeys(required_fields))
    all_props_clean = list(dict.fromkeys(all_contract_properties + clean_fields))

    # Globally unique question registry: separate EXPLICIT questions from advisory task.md instructions!
    questions: List[Dict[str, Any]] = []
    suggested_task_items: List[Dict[str, Any]] = []
    used_ids: Set[str] = set()
    seq = 0
    _hist_q_re = re.compile(
        r"(?:\bhistorical(?:ly)?\b|\bprevious(?:ly)?\b|\bold(?:er)?\s+version\b|\bsuperseded\b|\bprior\s+version\b|"
        r"\bchanged\s+from\b|\binitial\s+draft\b|\bdraft\b|\bv\d+(?:\.\d+)*\b|"
        r"历史|旧版|初稿|草案|早期版本|早期|之前|先前|原版|曾用|变更前|修订前)",
        re.IGNORECASE,
    )

    def add_q(orig_id: Optional[str], qtext: str, qtype: str, source_loc: str, compulsory: bool = True, extra: Optional[Dict[str, Any]] = None) -> None:
        nonlocal seq
        qt = qtext.strip()
        if not qt:
            return
        seq += 1
        if orig_id and orig_id not in used_ids:
            qid = orig_id
        elif orig_id:
            cand = f"{orig_id}__{qtype}_{seq}"
            sfx = 2
            while cand in used_ids:
                cand = f"{orig_id}__{qtype}_{seq}_{sfx}"
                sfx += 1
            qid = cand
        else:
            qid = f"Q{seq}"
            while qid in used_ids:
                seq += 1
                qid = f"Q{seq}"
        used_ids.add(qid)
        questions.append({
            "question_id": qid,
            "original_id": orig_id,
            "question_type": qtype,
            "question": qt,
            "is_compulsory": compulsory,
            "is_historical_scope": bool(_hist_q_re.search(qt)),
            "source_locator": source_loc,
            "extra": extra or {},
        })

    for qk in ("questions", "queries", "searches", "search_queries", "qa_tasks", "prompts"):
        qv = case_data.get(qk)
        if isinstance(qv, list):
            for idx, item in enumerate(qv):
                if isinstance(item, str):
                    add_q(None, item, qk, f"case.json#/{qk}/{idx}", compulsory=True)
                elif isinstance(item, dict):
                    qt = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                    oid = str(item.get("question_id") or item.get("search_id") or item.get("query_id") or item.get("id") or "").strip() or None
                    add_q(oid, str(qt), qk, f"case.json#/{qk}/{idx}", compulsory=True, extra=item)

    for qfile in ("questions.json", "queries.json", "qa_questions.json"):
        qp = input_dir / qfile
        if qp.is_file():
            try:
                qobj = json.loads(qp.read_text(encoding="utf-8", errors="replace"))
                qlist = qobj if isinstance(qobj, list) else (qobj.get("questions") or qobj.get("queries") or [])
                for idx, item in enumerate(qlist):
                    if isinstance(item, str):
                        add_q(None, item, "companion_questions", f"{qfile}#/{idx}", compulsory=True)
                    elif isinstance(item, dict):
                        qt = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                        oid = str(item.get("question_id") or item.get("search_id") or item.get("query_id") or item.get("id") or "").strip() or None
                        add_q(oid, str(qt), "companion_questions", f"{qfile}#/{idx}", compulsory=True, extra=item)
            except Exception:
                pass

    # Scan task.md:
    # (1) Real questions ending with ?/？ (prefixed OR bare standalone prose question) -> added with original ID if present (compulsory if prefixed/no JSON Qs, else suggested unless no JSON Qs!)
    # (2) Imperative procedural bullets (Locate/Find/Verify/Report/List...) -> NEVER forced as compulsory QA obligations when explicit questions exist!
    had_json_questions = len(questions) > 0
    seen_texts = {re.sub(r"\s+", " ", q["question"]).strip().lower() for q in questions}
    if task_text:
        for lno, ln in enumerate(task_text.splitlines(), 1):
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            m_qid = re.match(r"^(?:[-*]\s+)?((?:Q|S)\d+)\s*[:：.)]\s*(.{2,280}[？?])$", s)
            m_q = re.match(r"^(?:[-*]\s+|(?:问题\s*\d+|\d+[.)、])\s*[:：]?\s*)(.{2,280}[？?])$", s)
            m_bare_q = re.match(r"^([^#>*`\[\]]{4,280}[？?])$", s) if (not m_qid and not m_q and s.endswith(("?", "？"))) else None
            m_imp = re.match(
                r"^(?:[-*]|\d+[.)、])\s+((?:(?:Locate|Find|Search|Verify|Report|Identify|Retrieve|List)\b|查明|查找|定位|核实|检索|找出|列出).{4,240})$",
                s,
                re.IGNORECASE,
            )
            if m_qid:
                oid_m, cand = m_qid.group(1).strip(), m_qid.group(2).strip()
                norm_c = re.sub(r"\s+", " ", cand).strip().lower()
                if norm_c not in seen_texts:
                    seen_texts.add(norm_c)
                    add_q(oid_m, cand, "task_md_question", f"task.md#L{lno}", compulsory=True)
            elif m_q or m_bare_q:
                cand = (m_q.group(1) if m_q else m_bare_q.group(1)).strip()
                norm_c = re.sub(r"\s+", " ", cand).strip().lower()
                if norm_c not in seen_texts:
                    seen_texts.add(norm_c)
                    add_q(None, cand, "task_md_question", f"task.md#L{lno}", compulsory=(not had_json_questions or bool(m_q)))
            elif m_imp:
                cand = m_imp.group(1).strip()
                norm_c = re.sub(r"\s+", " ", cand).strip().lower()
                if norm_c not in seen_texts:
                    suggested_task_items.append({"text": cand, "source_locator": f"task.md#L{lno}"})

    # Only fall back to imperative search items if ZERO actual questions were discovered anywhere!
    if not questions and suggested_task_items:
        for item in suggested_task_items:
            if re.match(r"^(?:Locate|Find|Search|Retrieve|查找|检索|找出|定位|查明)\b", item["text"], re.IGNORECASE):
                add_q(None, item["text"], "task_md_search_fallback", item["source_locator"], compulsory=False)

    # Detect explicit non-disclosure policy in workorder
    non_disclosure_workorder = bool(
        re.search(r"(do\s+not\s+(?:publish|disclose|expose|quote)|prohibit.*disclos|confidential.*not\s+publish|禁止公开|不得披露|保密.*不得公开)", task_text + " " + json.dumps(case_data.get("permissions_policy") or case_data.get("access_rules") or "", ensure_ascii=False), re.IGNORECASE)
    )

    return {
        "case_id": str(case_id),
        "case_json": case_data,
        "task_md_full": task_text,
        "output_contract_raw": contract_raw,
        "output_contract_fields": clean_fields,
        "output_contract_all_properties": all_props_clean,
        "output_contract_types": field_types,
        "output_contract_nullable": field_nullable,
        "additional_properties_allowed": additional_properties_allowed,
        "required_output_files": list(dict.fromkeys(required_output_files)),
        "questions": questions,
        "suggested_task_items": suggested_task_items,
        "non_disclosure_workorder": non_disclosure_workorder,
    }


def write_json_atomic(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def write_text_atomic(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
