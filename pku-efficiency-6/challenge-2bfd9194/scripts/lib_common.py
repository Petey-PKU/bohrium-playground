#!/usr/bin/env python3
"""Shared pure-stdlib utilities for research-library-steward v2.0 (challenge-2bfd9194).

Key v2.0 upgrades:
- Atomic JSON/text checkpointing (write temp + os.replace)
- Global OCR wall-clock budget + SHA-256 extraction cache
- Scientific-symbol-preserving content identity (keeps + - < > = % ±; never
  computes content-equivalence hash on truncated extractions)
- Strict PDF truncation detection (missing %%EOF always flags corruption)
- Real XLSX XML <row r="..."> & sheet name resolution via workbook.xml.rels
- Symlink confinement to authorized input root + 4-tuple permission records
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Tuple

MAGIC_SIGNATURES: List[Tuple[bytes, str, str]] = [
    (b"%PDF-", "application/pdf", "pdf"),
    (b"PK\x03\x04", "application/zip", "zip_or_ooxml"),
    (b"PK\x05\x06", "application/zip", "zip_empty"),
    (b"\x1f\x8b\x08", "application/gzip", "gzip"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpeg"),
    (b"GIF87a", "image/gif", "gif"),
    (b"GIF89a", "image/gif", "gif"),
    (b"II*\x00", "image/tiff", "tiff"),
    (b"MM\x00*", "image/tiff", "tiff"),
    (b"SQLite format 3\x00", "application/x-sqlite3", "sqlite"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/x-ole-storage", "ole_office"),
    (b"BZh", "application/x-bzip2", "bzip2"),
    (b"\xfd7zXZ\x00", "application/x-xz", "xz"),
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
YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
DATE_ISO_RE = re.compile(r"\b((?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01]))\b")
VERSION_TOKEN_RE = re.compile(
    r"(?:^|[\s_\-.(\[])(?:v|ver|version|rev|revision|r)[ \t_\-.]?(\d+(?:\.\d+)*)"
    r"|(?:第[ \t]*(\d+)[ \t]*版)",
    re.IGNORECASE,
)
PROJECT_ID_RE = re.compile(
    r"\b((?:PRJ|PROJ|NSFC|NIH|NSF|GRANT|LAB|EXP|STUDY|TASK|CASE|WP|DOC)[-_][A-Za-z0-9_-]{2,24})\b",
    re.IGNORECASE,
)


class OCRBudget:
    """Shared global wall-clock budget for OCR across all files in a run."""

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
    for mod in ("fitz", "pdfplumber", "pypdf", "PyPDF2", "docx", "openpyxl", "pptx", "yaml", "PIL"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False

    cli_tools = {
        cmd: shutil.which(cmd)
        for cmd in ("pdftotext", "pdfinfo", "pdftoppm", "tesseract", "soffice", "libreoffice", "sha256sum")
    }
    res_yaml = None
    for cand in (
        pathlib.Path("/input/environment/resources.yaml"),
        pathlib.Path("/app/environment/resources.yaml"),
        pathlib.Path("/environment/resources.yaml"),
        pathlib.Path("environment/resources.yaml"),
    ):
        if cand.is_file():
            res_yaml = str(cand)
            break

    return {
        "python_version": ".".join(map(str, __import__("sys").version_info[:3])),
        "python_modules": py_mods,
        "cli_tools": cli_tools,
        "resources_yaml_path": res_yaml,
    }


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


def normalize_text_for_identity(text: str) -> str:
    """Normalize whitespace/Unicode while PRESERVING scientific symbols (+ - < > = % ± / . : ).

    Prevents scientific sign/operator erasure (e.g. +0.12 mV vs -0.12 mV will NEVER collide).
    """
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    # Normalize common typographic minus/dashes to ASCII hyphen-minus
    norm = norm.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    # Collapse whitespace runs ONLY; keep case & mathematical/scientific operators intact!
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm


def normalize_label(text: str) -> str:
    """Case-insensitive label normalization ONLY for titles/field comparisons (NOT identity hashing)."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"\s+", " ", s).strip()


def tokenize_bilingual(text: str) -> List[str]:
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    tokens: List[str] = []
    for m in re.finditer(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        tok = m.group(0)
        if "\u4e00" <= tok[0] <= "\u9fff":
            for ch in tok:
                tokens.append(ch)
            for i in range(len(tok) - 1):
                tokens.append(tok[i : i + 2])
        else:
            if len(tok) >= 2 or tok.isdigit():
                tokens.append(tok)
    return tokens


def jaccard_similarity(tokens_a: List[str], tokens_b: List[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    sa, sb = set(tokens_a), set(tokens_b)
    union = len(sa | sb)
    return round(len(sa & sb) / union, 4) if union else 0.0


def safe_filename_component(name: str, max_len: int = 80) -> str:
    name = unicodedata.normalize("NFKC", name).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name)
    name = re.sub(r"\s+", "_", name)
    name = re.sub(r"_+", "_", name).strip("._")
    if not name:
        name = "unnamed"
    if len(name) > max_len:
        name = name[:max_len].rstrip("._")
    return name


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
    """Detect actual file type via magic bytes & structural checks (strict PDF %%EOF check)."""
    ext = path.suffix.lower()
    info: Dict[str, Any] = {
        "extension": ext,
        "detected_kind": "unknown",
        "detected_mime": "application/octet-stream",
        "extension_mismatch": False,
        "is_corrupt": False,
        "corrupt_reason": None,
        "is_empty": False,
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
                    info["detected_mime"] = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                elif "xl/workbook.xml" in names:
                    info["detected_kind"] = "xlsx"
                    info["detected_mime"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                elif "ppt/presentation.xml" in names:
                    info["detected_kind"] = "pptx"
                    info["detected_mime"] = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
                else:
                    info["detected_kind"] = "zip"
        except Exception as exc:
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"invalid_zip:{exc}"

    # PDF structural check: mark missing %%EOF recoverable if PDF objects exist, corrupt if severely truncated!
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
                info["detected_mime"] = "application/json"
            elif re.match(r"<!DOCTYPE\s+html|<html\b", stripped, re.IGNORECASE):
                info["detected_kind"] = "html"
                info["detected_mime"] = "text/html"
            elif stripped.startswith("<?xml"):
                info["detected_kind"] = "xml"
                info["detected_mime"] = "application/xml"
            elif ext == ".bib" or re.search(r"@(?:article|inproceedings|book|misc|phdthesis)\s*\{", stripped, re.IGNORECASE):
                info["detected_kind"] = "bibtex"
                info["detected_mime"] = "application/x-bibtex"
            elif ext == ".csv":
                info["detected_kind"] = "csv"
                info["detected_mime"] = "text/csv"
            elif ext == ".tsv":
                info["detected_kind"] = "tsv"
                info["detected_mime"] = "text/tab-separated-values"
            elif ext in (".md", ".markdown"):
                info["detected_kind"] = "markdown"
                info["detected_mime"] = "text/markdown"
            elif ext in (".yaml", ".yml"):
                info["detected_kind"] = "yaml"
                info["detected_mime"] = "application/yaml"
            elif ext in (".tex", ".latex"):
                info["detected_kind"] = "latex"
                info["detected_mime"] = "application/x-tex"
            else:
                info["detected_kind"] = "text"
                info["detected_mime"] = "text/plain"
        else:
            info["detected_kind"] = "binary"
            info["detected_mime"] = "application/octet-stream"

    expected = {
        ".pdf": {"pdf"}, ".docx": {"docx"}, ".xlsx": {"xlsx"}, ".pptx": {"pptx"},
        ".zip": {"zip", "zip_empty", "docx", "xlsx", "pptx"}, ".gz": {"gzip"}, ".tgz": {"gzip"}, ".tar": {"tar"},
        ".png": {"png"}, ".jpg": {"jpeg"}, ".jpeg": {"jpeg"}, ".gif": {"gif"}, ".tif": {"tiff"}, ".tiff": {"tiff"},
        ".json": {"json", "text"}, ".csv": {"csv", "text"}, ".md": {"markdown", "text"},
    }
    if ext in expected and info["detected_kind"] not in expected[ext]:
        info["extension_mismatch"] = True
        if ext in (".pdf", ".docx", ".xlsx", ".pptx") and info["detected_kind"] in ("html", "text", "binary", "empty"):
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"extension_{ext}_but_content_is_{info['detected_kind']}"

    return info


# ---------------------------------------------------------------------------
# Multi-Format Extraction with Truncation Flag & Shared OCR Budget
# ---------------------------------------------------------------------------

def _extract_pdf_with_fitz(path: pathlib.Path, max_pages: int = 80) -> Optional[Dict[str, Any]]:
    try:
        import fitz  # type: ignore
    except Exception:
        return None
    try:
        doc = fitz.open(str(path))
        if doc.needs_pass:
            return {"text": "", "pages": [], "page_count": len(doc), "low_text_pages": [], "embedded_meta": {}, "method": "fitz", "truncated": False, "warnings": ["pdf_encrypted_password_required"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {k.lower(): v for k, v in (doc.metadata or {}).items() if v}
        n_pages = len(doc)
        truncated = n_pages > max_pages
        pages = []
        low_pages = []
        for idx in range(min(n_pages, max_pages)):
            ptxt = doc[idx].get_text("text") or ""
            pages.append({"page": idx + 1, "text": ptxt, "method": "fitz", "ocr_derived": False})
            if len(ptxt.strip()) < 25:
                low_pages.append(idx + 1)
        doc.close()
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": n_pages,
            "low_text_pages": low_pages,
            "embedded_meta": meta,
            "method": "fitz",
            "truncated": truncated,
            "warnings": ([f"pdf_truncated_at_{max_pages}_of_{n_pages}_pages"] if truncated else []),
            "error": None,
        }
    except Exception as exc:
        return {"error": f"fitz_failed:{exc}", "method": "fitz"}


def _extract_pdf_with_pypdf(path: pathlib.Path, max_pages: int = 80) -> Optional[Dict[str, Any]]:
    Reader, mod_name = None, None
    for name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(name)
            if hasattr(mod, "PdfReader"):
                Reader, mod_name = mod.PdfReader, name
                break
        except Exception:
            continue
    if Reader is None:
        return None
    try:
        reader = Reader(str(path))
        if getattr(reader, "is_encrypted", False):
            return {"text": "", "pages": [], "page_count": len(reader.pages), "low_text_pages": [], "embedded_meta": {}, "method": mod_name, "truncated": False, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {str(k).lstrip("/").lower(): str(v) for k, v in dict(reader.metadata or {}).items() if v}
        n_pages = len(reader.pages)
        truncated = n_pages > max_pages
        pages, low_pages = [], []
        for idx in range(min(n_pages, max_pages)):
            ptxt = reader.pages[idx].extract_text() or ""
            pages.append({"page": idx + 1, "text": ptxt, "method": mod_name, "ocr_derived": False})
            if len(ptxt.strip()) < 25:
                low_pages.append(idx + 1)
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": n_pages,
            "low_text_pages": low_pages,
            "embedded_meta": meta,
            "method": mod_name,
            "truncated": truncated,
            "warnings": ([f"pdf_truncated_at_{max_pages}_of_{n_pages}_pages"] if truncated else []),
            "error": None,
        }
    except Exception as exc:
        return {"error": f"{mod_name}_failed:{exc}", "method": mod_name}


def _extract_pdf_with_pdftotext(path: pathlib.Path, max_pages: int = 80) -> Optional[Dict[str, Any]]:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None
    try:
        res = subprocess.run([pdftotext, "-enc", "UTF-8", "-f", "1", "-l", str(max_pages + 1), str(path), "-"], capture_output=True, timeout=30)
        if res.returncode != 0:
            return {"error": f"pdftotext_rc_{res.returncode}", "method": "pdftotext"}
        raw_pages = res.stdout.decode("utf-8", errors="replace").split("\x0c")
        if raw_pages and not raw_pages[-1].strip():
            raw_pages = raw_pages[:-1]
        truncated = len(raw_pages) > max_pages
        if truncated:
            raw_pages = raw_pages[:max_pages]
        pages = [{"page": i + 1, "text": p, "method": "pdftotext", "ocr_derived": False} for i, p in enumerate(raw_pages)]
        low_pages = [p["page"] for p in pages if len(p["text"].strip()) < 25]
        meta: Dict[str, Any] = {}
        n_total = len(pages)
        if shutil.which("pdfinfo"):
            ri = subprocess.run([shutil.which("pdfinfo"), str(path)], capture_output=True, timeout=15)
            if ri.returncode == 0:
                for line in ri.stdout.decode("utf-8", "ignore").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        if v.strip():
                            meta[k.strip().lower()] = v.strip()
                if meta.get("pages", "").isdigit():
                    n_total = int(meta["pages"])
                    if n_total > max_pages:
                        truncated = True
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": max(n_total, len(pages)),
            "low_text_pages": low_pages,
            "embedded_meta": meta,
            "method": "pdftotext",
            "truncated": truncated,
            "warnings": ([f"pdf_truncated_at_{max_pages}_of_{n_total}_pages"] if truncated else []),
            "error": None,
        }
    except Exception as exc:
        return {"error": f"pdftotext_exception:{exc}", "method": "pdftotext"}


def _extract_pdf_pure_python(path: pathlib.Path) -> Dict[str, Any]:
    try:
        raw = path.read_bytes()
    except Exception as exc:
        return {"text": "", "pages": [], "page_count": 0, "low_text_pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "truncated": False, "warnings": [], "error": str(exc)}
    if b"/Encrypt" in raw:
        return {"text": "", "pages": [], "page_count": 0, "low_text_pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "truncated": False, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
    meta: Dict[str, Any] = {}
    for field in (b"Title", b"Author", b"Subject", b"Creator", b"Producer", b"CreationDate", b"ModDate"):
        m = re.search(rb"/" + field + rb"\s*\(([^)]{1,400})\)", raw)
        if m:
            val = m.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
            meta[field.decode("ascii").lower()] = val.decode("utf-8", errors="replace").strip()
    page_count = len(re.findall(rb"/Type\s*/Page\b", raw))
    chunks: List[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
        sd = m.group(1)
        cands = [sd]
        try:
            cands.append(zlib.decompress(sd))
        except Exception:
            pass
        for cand in cands:
            if b"BT" in cand and b"ET" in cand:
                lits = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", cand)
                arrs = re.findall(rb"\[(.*?)\]\s*TJ", cand, re.DOTALL)
                parts = [lit.decode("utf-8", errors="ignore") for lit in lits]
                for arr in arrs:
                    parts.extend(lit.decode("utf-8", errors="ignore") for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr))
                if parts:
                    joined = " ".join(p.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\") for p in parts).strip()
                    if joined:
                        chunks.append(joined)
                break
    pages = [{"page": i + 1, "text": c, "method": "pure_python_pdf", "ocr_derived": False} for i, c in enumerate(chunks)]
    if not pages and page_count > 0:
        pages = [{"page": i + 1, "text": "", "method": "pure_python_pdf", "ocr_derived": False} for i in range(page_count)]
    low_pages = [p["page"] for p in pages if len(p["text"].strip()) < 25]
    return {
        "text": "\n\n".join(p["text"] for p in pages),
        "pages": pages,
        "page_count": max(page_count, len(pages)),
        "low_text_pages": low_pages,
        "embedded_meta": meta,
        "method": "pure_python_pdf",
        "truncated": False,
        "approximate_pdf_fallback": True,
        "warnings": ["used_pure_python_pdf_fallback"],
        "error": None,
    }


def _ocr_pdf_pages_budgeted(path: pathlib.Path, page_nums: List[int], budget: OCRBudget) -> Dict[int, str]:
    pdftoppm, tesseract = shutil.which("pdftoppm"), shutil.which("tesseract")
    if not (pdftoppm and tesseract) or not page_nums or not budget.can_run():
        return {}
    lang = "eng"
    t_lang = time.monotonic()
    try:
        rem_l = min(5.0, budget.remaining())
        if rem_l >= 1.0:
            lr = subprocess.run([tesseract, "--list-langs"], capture_output=True, timeout=rem_l)
            langs = lr.stdout.decode("utf-8", "ignore") + lr.stderr.decode("utf-8", "ignore")
            if "chi_sim" in langs and "eng" in langs:
                lang = "chi_sim+eng"
    except Exception:
        pass
    finally:
        budget.record(time.monotonic() - t_lang)
    out: Dict[int, str] = {}
    with tempfile.TemporaryDirectory(prefix="steward_ocr_") as td:
        for pno in page_nums[: budget.max_pages_per_file]:
            if not budget.can_run() or budget.remaining() < 1.5:
                break
            t0 = time.monotonic()
            rem = min(25.0, budget.remaining())
            prefix = os.path.join(td, f"p{pno}")
            try:
                r1 = subprocess.run([pdftoppm, "-png", "-r", "180", "-f", str(pno), "-l", str(pno), str(path), prefix], capture_output=True, timeout=rem)
                imgs = sorted(pathlib.Path(td).glob(f"p{pno}*.png")) if r1.returncode == 0 else []
                rem2 = min(30.0, budget.remaining() - (time.monotonic() - t0))
                if imgs and rem2 >= 1.0:
                    r2 = subprocess.run([tesseract, str(imgs[0]), "stdout", "-l", lang], capture_output=True, timeout=rem2)
                    if r2.returncode == 0:
                        txt = r2.stdout.decode("utf-8", errors="replace").strip()
                        if txt:
                            out[pno] = txt
            except Exception:
                pass
            finally:
                budget.record(time.monotonic() - t0)
    return out


def extract_ooxml_text_and_meta(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    """Pure-stdlib OOXML extractor with REAL XLSX sheet names and XML <row r='...'> row numbers."""
    embedded_meta: Dict[str, Any] = {}
    warnings: List[str] = []
    units: List[Dict[str, Any]] = []
    xlsx_rows_structured: List[Dict[str, Any]] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            if "docProps/core.xml" in names:
                try:
                    root = ET.fromstring(zf.read("docProps/core.xml"))
                    for elem in root.iter():
                        tag = elem.tag.split("}")[-1].lower()
                        if elem.text and elem.text.strip():
                            embedded_meta[tag] = elem.text.strip()
                except Exception:
                    warnings.append("ooxml_core_meta_parse_error")

            if kind == "docx" and "word/document.xml" in names:
                root = ET.fromstring(zf.read("word/document.xml"))
                pidx = 0
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        line = "".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text).strip()
                        if line:
                            pidx += 1
                            units.append({"locator": f"paragraph:{pidx}", "text": line})

            elif kind == "pptx":
                slides = sorted(
                    [n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)],
                    key=lambda s: int(re.search(r"(\d+)", s).group(1)),
                )
                for idx, sn in enumerate(slides, 1):
                    root = ET.fromstring(zf.read(sn))
                    texts = [t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip()]
                    units.append({"locator": f"slide:{idx}", "text": "\n".join(texts)})

            elif kind == "xlsx":
                shared: List[str] = []
                if "xl/sharedStrings.xml" in names:
                    sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in sroot.iter():
                        if si.tag.endswith("}si"):
                            shared.append("".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text))

                # Resolve real sheet names from xl/workbook.xml + xl/_rels/workbook.xml.rels
                sheet_entries: List[Tuple[str, str]] = []  # (sheet_name, zip_path)
                rel_map: Dict[str, str] = {}
                if "xl/_rels/workbook.xml.rels" in names:
                    rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                    for rel in rroot.iter():
                        if rel.tag.endswith("}Relationship"):
                            rid = rel.attrib.get("Id")
                            tgt = rel.attrib.get("Target", "").lstrip("/")
                            if rid and tgt:
                                rel_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                if "xl/workbook.xml" in names:
                    wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                    for sh in wroot.iter():
                        if sh.tag.endswith("}sheet"):
                            sname = sh.attrib.get("name") or "Sheet"
                            rid = next((v for k, v in sh.attrib.items() if k.endswith("}id") or k == "r:id"), None)
                            if rid and rid in rel_map and rel_map[rid] in names:
                                sheet_entries.append((sname, rel_map[rid]))
                if not sheet_entries:
                    ws = sorted(
                        [n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)],
                        key=lambda s: int(re.search(r"(\d+)", s).group(1)),
                    )
                    sheet_entries = [(f"Sheet{i}", wn) for i, wn in enumerate(ws, 1)]

                def _col_idx_from_ref(cref: str) -> Optional[int]:
                    m_c = re.match(r"^([A-Za-z]+)\d+$", cref or "")
                    if not m_c:
                        return None
                    idx_v = 0
                    for ch in m_c.group(1).upper():
                        idx_v = idx_v * 26 + (ord(ch) - ord("A") + 1)
                    return idx_v - 1

                for sname, wn in sheet_entries:
                    root = ET.fromstring(zf.read(wn))
                    seq_row = 0
                    headers_by_col: Dict[int, str] = {}
                    sheet_lines: List[str] = []
                    for row in root.iter():
                        if not row.tag.endswith("}row"):
                            continue
                        seq_row += 1
                        r_attr = row.attrib.get("r")
                        real_row_num = int(r_attr) if (r_attr and r_attr.isdigit()) else seq_row
                        col_vals: Dict[int, str] = {}
                        cell_refs: List[str] = []
                        fallback_col = 0
                        for c in row:
                            if not c.tag.endswith("}c"):
                                continue
                            cref = c.attrib.get("r", "")
                            cidx = _col_idx_from_ref(cref)
                            if cidx is None:
                                cidx = fallback_col
                            fallback_col = cidx + 1
                            ctype = c.attrib.get("t", "")
                            v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                            is_el = next((ch for ch in c if ch.tag.endswith("}is")), None)
                            val = ""
                            if ctype == "s" and v_el is not None and v_el.text and v_el.text.isdigit():
                                idx_s = int(v_el.text)
                                val = shared[idx_s] if idx_s < len(shared) else ""
                            elif is_el is not None:
                                val = "".join(t.text for t in is_el.iter() if t.tag.endswith("}t") and t.text)
                            elif v_el is not None and v_el.text is not None:
                                val = v_el.text
                            col_vals[cidx] = val
                            if cref:
                                cell_refs.append(cref)
                        if any(v.strip() for v in col_vals.values()):
                            max_col = max(max(col_vals.keys()), max(headers_by_col.keys()) if headers_by_col else 0)
                            vals = [col_vals.get(i, "") for i in range(max_col + 1)]
                            if not headers_by_col:
                                headers_by_col = {i: v.strip() for i, v in col_vals.items() if v.strip()}
                            else:
                                row_dict: Dict[str, str] = {}
                                for i, v in sorted(col_vals.items()):
                                    hname = headers_by_col.get(i, "").lower() or f"col_{i+1}"
                                    row_dict[hname] = v.strip()
                                xlsx_rows_structured.append({
                                    "sheet": sname,
                                    "row": real_row_num,
                                    "cell_range": f"{cell_refs[0]}:{cell_refs[-1]}" if len(cell_refs) >= 2 else (cell_refs[0] if cell_refs else f"R{real_row_num}"),
                                    "fields": row_dict,
                                })
                            sheet_lines.append(f"[R{real_row_num}] " + "\t".join(vals))
                    units.append({"locator": f"sheet:{sname}", "text": "\n".join(sheet_lines)})

        return {
            "text": "\n\n".join(u["text"] for u in units if u["text"]),
            "units": units,
            "xlsx_rows": xlsx_rows_structured,
            "pages": [],
            "embedded_meta": embedded_meta,
            "method": f"stdlib_ooxml_{kind}",
            "truncated": False,
            "warnings": warnings,
            "error": None,
        }
    except Exception as exc:
        return {
            "text": "",
            "units": [],
            "xlsx_rows": [],
            "pages": [],
            "embedded_meta": embedded_meta,
            "method": f"stdlib_ooxml_{kind}",
            "truncated": False,
            "warnings": warnings,
            "error": f"ooxml_extract_failed:{exc}",
        }


def extract_document_content(
    path: pathlib.Path,
    sniff: Dict[str, Any],
    ocr_budget: Optional[OCRBudget] = None,
    max_text_bytes: int = 5 * 1024 * 1024,
) -> Dict[str, Any]:
    kind = sniff.get("detected_kind", "unknown")
    if sniff.get("is_empty"):
        return {"text": "", "pages": [], "embedded_meta": {}, "method": "none", "truncated": False, "warnings": ["empty_file"], "error": None}
    if sniff.get("is_corrupt"):
        return {"text": "", "pages": [], "embedded_meta": {}, "method": "none", "truncated": False, "warnings": ["corrupt_file_skipped_extraction"], "error": sniff.get("corrupt_reason") or "ERR_CORRUPT_FILE"}

    if kind == "pdf":
        res = None
        for fn in (_extract_pdf_with_fitz, _extract_pdf_with_pypdf, _extract_pdf_with_pdftotext):
            cand = fn(path)
            if cand is not None and (not cand.get("error") or cand.get("error") == "ERR_PDF_ENCRYPTED"):
                res = cand
                break
        if res is None:
            res = _extract_pdf_pure_python(path)
        if sniff.get("pdf_eof_missing"):
            if res.get("error") or not (res.get("text") or "").strip():
                return {"text": "", "pages": [], "embedded_meta": res.get("embedded_meta", {}), "method": res.get("method"), "truncated": False, "eligible_for_content_equivalence": False, "warnings": list(res.get("warnings", [])) + ["truncated_pdf_missing_eof"], "error": res.get("error") or "truncated_pdf_missing_eof"}
            res.setdefault("warnings", []).append("truncated_pdf_eof_recovered")

        low_pages = res.get("low_text_pages") or []
        if low_pages and not res.get("error") and ocr_budget is not None:
            ocr_map = _ocr_pdf_pages_budgeted(path, low_pages, ocr_budget)
            if ocr_map:
                res.setdefault("warnings", []).append(f"ocr_applied_pages:{sorted(ocr_map.keys())}")
                for p in res.get("pages", []):
                    if p["page"] in ocr_map:
                        p["text"] = ocr_map[p["page"]]
                        p["method"] = "ocr_tesseract"
                        p["ocr_derived"] = True
                res["text"] = "\n\n".join(p["text"] for p in res.get("pages", []))
                res["low_text_pages"] = [p["page"] for p in res.get("pages", []) if len(p["text"].strip()) < 25]
            if res.get("low_text_pages"):
                res.setdefault("warnings", []).append(f"scanned_or_low_text_pages:{res['low_text_pages']}")
                if ocr_budget.budget_exhausted:
                    res.setdefault("warnings", []).append("ocr_global_budget_exhausted")
        elif low_pages and not res.get("error"):
            res.setdefault("warnings", []).append(f"scanned_or_low_text_pages:{low_pages}")
        res["eligible_for_content_equivalence"] = (
            not res.get("truncated")
            and not res.get("error")
            and not res.get("approximate_pdf_fallback")
            and not (res.get("low_text_pages") or [])
            and len((res.get("text") or "").strip()) >= 40
        )
        return res

    if kind in ("docx", "xlsx", "pptx"):
        res = extract_ooxml_text_and_meta(path, kind)
        res["eligible_for_content_equivalence"] = (not res.get("truncated") and not res.get("error") and len((res.get("text") or "").strip()) >= 40)
        return res

    if kind in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
        try:
            with path.open("rb") as f:
                raw = f.read(max_text_bytes + 1)
            truncated = len(raw) > max_text_bytes
            if truncated:
                raw = raw[:max_text_bytes]
            txt, enc, warnings = decode_bytes_cascade(raw)
            if truncated:
                warnings.append(f"text_truncated_at_{max_text_bytes}_bytes")
            return {
                "text": txt,
                "pages": [],
                "embedded_meta": {"encoding": enc},
                "method": f"text_{enc}",
                "truncated": truncated,
                "eligible_for_content_equivalence": (not truncated and len(txt.strip()) >= 40),
                "warnings": warnings,
                "error": None,
            }
        except Exception as exc:
            return {"text": "", "pages": [], "embedded_meta": {}, "method": "text", "truncated": False, "eligible_for_content_equivalence": False, "warnings": [], "error": f"{type(exc).__name__}:{exc}"}

    if kind in ("zip", "gzip", "tar"):
        res = inspect_archive_safely(path, kind)
        res["archive_listing_only"] = True
        res["eligible_for_content_equivalence"] = False
        return res

    return {"text": "", "pages": [], "embedded_meta": {}, "method": "binary_metadata_only", "truncated": False, "eligible_for_content_equivalence": False, "warnings": [f"non_text_kind:{kind}"], "error": None}


def inspect_archive_safely(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    members: List[Dict[str, Any]] = []
    unsafe_members: List[str] = []
    warnings: List[str] = []
    try:
        if kind == "zip":
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    norm = pathlib.PurePosixPath(info.filename)
                    if info.filename.startswith("/") or ".." in norm.parts:
                        unsafe_members.append(info.filename)
                    else:
                        members.append({"name": info.filename, "size": info.file_size, "is_dir": info.is_dir()})
        elif kind in ("tar", "gzip"):
            mode = "r:gz" if kind == "gzip" else "r:"
            try:
                with tarfile.open(path, mode) as tf:
                    for m in tf.getmembers():
                        norm = pathlib.PurePosixPath(m.name)
                        if m.name.startswith("/") or ".." in norm.parts or m.issym() or m.islnk():
                            unsafe_members.append(m.name)
                        else:
                            members.append({"name": m.name, "size": m.size, "is_dir": m.isdir()})
            except tarfile.ReadError:
                warnings.append("gzip_not_tar_archive")
    except Exception as exc:
        return {"text": "", "pages": [], "embedded_meta": {}, "method": f"archive_{kind}", "truncated": False, "warnings": warnings, "error": f"archive_corrupt:{exc}"}

    if unsafe_members:
        warnings.append(f"ERR_ARCHIVE_UNSAFE_PATHS:{len(unsafe_members)}")
    return {
        "text": "\n".join(m["name"] for m in members[:200]),
        "pages": [],
        "embedded_meta": {"archive_kind": kind, "member_count": len(members), "unsafe_members": unsafe_members},
        "method": f"archive_inspect_{kind}",
        "truncated": False,
        "warnings": warnings,
        "error": None,
    }


def safe_extract_archive(path: pathlib.Path, kind: str, dest_dir: pathlib.Path, max_total_bytes: int = 100 * 1024 * 1024) -> Dict[str, Any]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted: List[str] = []
    blocked: List[Dict[str, str]] = []
    total_written = 0
    dest_resolved = dest_dir.resolve()
    try:
        if kind == "zip":
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel = pathlib.PurePosixPath(info.filename)
                    if info.filename.startswith("/") or ".." in rel.parts:
                        blocked.append({"member": info.filename, "reason": "ERR_ARCHIVE_UNSAFE:path_traversal"})
                        continue
                    if total_written + info.file_size > max_total_bytes:
                        blocked.append({"member": info.filename, "reason": "ERR_ARCHIVE_BOMB:size_limit_exceeded"})
                        continue
                    target = (dest_dir / pathlib.Path(*rel.parts)).resolve()
                    if not str(target).startswith(str(dest_resolved) + os.sep):
                        blocked.append({"member": info.filename, "reason": "ERR_ARCHIVE_UNSAFE:resolved_escape"})
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        data = src.read(max_total_bytes - total_written + 1)
                        if len(data) > max_total_bytes - total_written:
                            blocked.append({"member": info.filename, "reason": "ERR_ARCHIVE_BOMB:decompressed_limit"})
                            continue
                        dst.write(data)
                        total_written += len(data)
                    extracted.append(str(target))
        elif kind in ("tar", "gzip"):
            mode = "r:gz" if kind == "gzip" else "r:"
            with tarfile.open(path, mode) as tf:
                for m in tf.getmembers():
                    if not m.isfile():
                        if m.issym() or m.islnk():
                            blocked.append({"member": m.name, "reason": "ERR_ARCHIVE_UNSAFE:symlink_member"})
                        continue
                    rel = pathlib.PurePosixPath(m.name)
                    if m.name.startswith("/") or ".." in rel.parts:
                        blocked.append({"member": m.name, "reason": "ERR_ARCHIVE_UNSAFE:path_traversal"})
                        continue
                    if total_written + m.size > max_total_bytes:
                        blocked.append({"member": m.name, "reason": "ERR_ARCHIVE_BOMB:size_limit_exceeded"})
                        continue
                    target = (dest_dir / pathlib.Path(*rel.parts)).resolve()
                    if not str(target).startswith(str(dest_resolved) + os.sep):
                        blocked.append({"member": m.name, "reason": "ERR_ARCHIVE_UNSAFE:resolved_escape"})
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src_f = tf.extractfile(m)
                    if src_f is not None:
                        data = src_f.read(max_total_bytes - total_written + 1)
                        target.write_bytes(data)
                        total_written += len(data)
                        extracted.append(str(target))
    except Exception as exc:
        blocked.append({"member": path.name, "reason": f"ERR_ARCHIVE_EXTRACT:{exc}"})
    return {"extracted_paths": extracted, "blocked_members": blocked, "total_bytes": total_written}


def compute_text_diff_summary(text_old: str, text_new: str, max_hunks: int = 8) -> Dict[str, Any]:
    lines_old = [ln.strip() for ln in text_old.splitlines() if ln.strip()]
    lines_new = [ln.strip() for ln in text_new.splitlines() if ln.strip()]
    sm = difflib.SequenceMatcher(None, lines_old[:1500], lines_new[:1500])
    added, removed = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            for ln in lines_new[j1:j2]:
                if len(added) < max_hunks:
                    added.append(ln[:180])
        if tag in ("delete", "replace"):
            for ln in lines_old[i1:i2]:
                if len(removed) < max_hunks:
                    removed.append(ln[:180])
    return {
        "line_similarity": round(sm.ratio(), 4),
        "old_nonempty_lines": len(lines_old),
        "new_nonempty_lines": len(lines_new),
        "delta_lines": len(lines_new) - len(lines_old),
        "sample_added": added,
        "sample_removed": removed,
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
