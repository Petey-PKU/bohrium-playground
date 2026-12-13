#!/usr/bin/env python3
"""Shared pure-stdlib utilities for research-library-steward (challenge-2bfd9194).

Designed for zero hard external dependencies (Python 3.9+ stdlib core) while
automatically probing and utilizing preinstalled container tools (PyMuPDF/fitz,
pdfplumber, pypdf, pdftotext, pdftoppm+tesseract OCR, openpyxl, python-docx)
with full provenance tracking and deterministic fallbacks.
"""

from __future__ import annotations

import csv
import datetime as dt
import difflib
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants & Patterns
# ---------------------------------------------------------------------------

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

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".bib", ".bibtex",
    ".tex", ".latex", ".xml", ".html", ".htm", ".svg", ".py", ".r", ".sh",
    ".sql", ".log", ".eml", ".ris", ".enw", ".csl",
}

ADMIN_NOTE_NAME_RE = re.compile(
    r"(version|changelog|history|readme|note|memo|manifest|alias|errata|"
    r"workorder|repair|audit|index|status|handover|catalog|inventory|"
    r"变更|版本|说明|清单|备注|勘误|别名|记录|交接|目录)",
    re.IGNORECASE,
)

ADMIN_DIRECTIVE_RE = re.compile(
    r"(supersede[sd]?|replace[sd]?|obsolete|deprecated|canonical|alias(?:es)?|"
    r"retract(?:ed)?|errat(?:a|um)|quarantine|corrupt(?:ed)?|missing|"
    r"替代|取代|作废|废弃|淘汰|现行|最新|定稿|覆盖|勘误|别名|副本|损坏|缺页|无权限)",
    re.IGNORECASE,
)

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
DATE_ISO_RE = re.compile(r"\b((?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01]))\b")
VERSION_TOKEN_RE = re.compile(
    r"(?:^|[\s_\-.(\[])(?:v|ver|version|rev|revision|r)[\s_\-.]?(\d+(?:\.\d+)*)"
    r"|(?:第\s*(\d+)\s*版)",
    re.IGNORECASE,
)
PROJECT_ID_RE = re.compile(
    r"\b((?:PRJ|PROJ|NSFC|NIH|NSF|GRANT|LAB|EXP|STUDY|TASK|CASE|WP|DOC)[-_][A-Za-z0-9_-]{2,24})\b",
    re.IGNORECASE,
)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def detect_available_tools() -> Dict[str, Any]:
    """Probe container Python packages and CLI utilities without failing."""
    py_mods: Dict[str, bool] = {}
    for mod in ("fitz", "pdfplumber", "pypdf", "PyPDF2", "docx", "openpyxl", "pptx", "yaml", "PIL"):
        try:
            __import__(mod)
            py_mods[mod] = True
        except Exception:
            py_mods[mod] = False

    cli_tools: Dict[str, Optional[str]] = {}
    for cmd in ("pdftotext", "pdfinfo", "pdftoppm", "tesseract", "soffice", "libreoffice", "file", "sha256sum"):
        cli_tools[cmd] = shutil.which(cmd)

    resources_yaml_path = None
    for candidate in (
        pathlib.Path("/input/environment/resources.yaml"),
        pathlib.Path("/app/environment/resources.yaml"),
        pathlib.Path("/environment/resources.yaml"),
        pathlib.Path("environment/resources.yaml"),
    ):
        if candidate.is_file():
            resources_yaml_path = str(candidate)
            break

    return {
        "python_version": ".".join(map(str, __import__("sys").version_info[:3])),
        "python_modules": py_mods,
        "cli_tools": cli_tools,
        "resources_yaml_path": resources_yaml_path,
    }


def sha256_file(path: pathlib.Path, chunk_size: int = 1024 * 1024) -> Tuple[Optional[str], Optional[str]]:
    """Return (hex_sha256, error_message) using streaming reads."""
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
    """Normalize text for content-equivalent alias detection (NFKC + fold whitespace/punct)."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text).lower()
    norm = re.sub(r"\s+", " ", norm).strip()
    # Keep alphanumeric and CJK characters for robust equivalence across formatting diffs
    compact = re.sub(r"[^\w\u4e00-\u9fff]+", " ", norm)
    return re.sub(r"\s+", " ", compact).strip()


def tokenize_bilingual(text: str) -> List[str]:
    """Tokenize English/alphanumeric words + CJK character bigrams for similarity."""
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    tokens: List[str] = []
    for m in re.finditer(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        tok = m.group(0)
        if "\u4e00" <= tok[0] <= "\u9fff":
            if len(tok) == 1:
                tokens.append(tok)
            else:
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
    inter = len(sa & sb)
    union = len(sa | sb)
    return round(inter / union, 4) if union else 0.0


def safe_filename_component(name: str, max_len: int = 80) -> str:
    """Normalize filename component safely while preserving readable Unicode/CJK."""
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
    """Decode text bytes trying UTF-8-SIG, UTF-8, GB18030, Latin-1."""
    warnings: List[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig", warnings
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
    """Detect actual file type via magic bytes and container structure, NOT extension."""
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

    # Check binary magic bytes
    for sig, mime, kind in MAGIC_SIGNATURES:
        if head.startswith(sig):
            info["detected_mime"] = mime
            info["detected_kind"] = kind
            break

    # Refine tar archive (ustar magic at offset 257)
    if info["detected_kind"] == "unknown" and len(head) >= 265 and head[257:262] == b"ustar":
        info["detected_kind"] = "tar"
        info["detected_mime"] = "application/x-tar"

    # Refine ZIP / OOXML containers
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

    # Refine PDF structural check
    if info["detected_kind"] == "pdf":
        try:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 2048))
                tail = f.read(2048)
            if b"%%EOF" not in tail and b"endobj" not in tail:
                info["is_corrupt"] = True
                info["corrupt_reason"] = "truncated_pdf_missing_eof"
        except Exception as exc:
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"pdf_tail_check_failed:{exc}"

    # If not matched by binary magic, check if text
    if info["detected_kind"] == "unknown":
        nul_count = head.count(b"\x00")
        # Detect UTF-16 BOM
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

    # Check extension mismatch
    expected_by_ext = {
        ".pdf": {"pdf"},
        ".docx": {"docx"},
        ".xlsx": {"xlsx"},
        ".pptx": {"pptx"},
        ".zip": {"zip", "zip_empty", "docx", "xlsx", "pptx"},
        ".gz": {"gzip"},
        ".tgz": {"gzip"},
        ".tar": {"tar"},
        ".png": {"png"},
        ".jpg": {"jpeg"},
        ".jpeg": {"jpeg"},
        ".gif": {"gif"},
        ".tif": {"tiff"},
        ".tiff": {"tiff"},
        ".json": {"json", "text"},
        ".csv": {"csv", "text"},
        ".md": {"markdown", "text"},
    }
    if ext in expected_by_ext and info["detected_kind"] not in expected_by_ext[ext]:
        info["extension_mismatch"] = True
        if ext in (".pdf", ".docx", ".xlsx", ".pptx") and info["detected_kind"] in ("html", "text", "binary", "empty"):
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"extension_{ext}_but_content_is_{info['detected_kind']}"

    return info


# ---------------------------------------------------------------------------
# Multi-Format Content & Metadata Extraction
# ---------------------------------------------------------------------------

def _extract_pdf_with_fitz(path: pathlib.Path, max_pages: int = 80) -> Optional[Dict[str, Any]]:
    try:
        import fitz  # type: ignore
    except Exception:
        return None
    try:
        doc = fitz.open(str(path))
        if doc.needs_pass:
            return {
                "text": "",
                "pages": [],
                "page_count": len(doc),
                "embedded_meta": {},
                "method": "fitz",
                "warnings": ["pdf_encrypted_password_required"],
                "error": "ERR_PDF_ENCRYPTED",
            }
        meta = dict(doc.metadata or {})
        pages: List[Dict[str, Any]] = []
        low_text_pages: List[int] = []
        n_pages = len(doc)
        for idx in range(min(n_pages, max_pages)):
            ptxt = doc[idx].get_text("text") or ""
            pages.append({"page": idx + 1, "text": ptxt, "method": "fitz"})
            if len(ptxt.strip()) < 30:
                low_text_pages.append(idx + 1)
        doc.close()
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": n_pages,
            "low_text_pages": low_text_pages,
            "embedded_meta": {k.lower(): v for k, v in meta.items() if v},
            "method": "fitz",
            "warnings": (["pdf_truncated_at_max_pages"] if n_pages > max_pages else []),
            "error": None,
        }
    except Exception as exc:
        return {"error": f"fitz_failed:{exc}", "method": "fitz"}


def _extract_pdf_with_pypdf(path: pathlib.Path, max_pages: int = 80) -> Optional[Dict[str, Any]]:
    Reader = None
    mod_name = None
    for name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(name)
            Reader = getattr(mod, "PdfReader", None)
            if Reader is not None:
                mod_name = name
                break
        except Exception:
            continue
    if Reader is None:
        return None
    try:
        reader = Reader(str(path))
        if getattr(reader, "is_encrypted", False):
            return {
                "text": "",
                "pages": [],
                "page_count": len(reader.pages),
                "embedded_meta": {},
                "method": mod_name,
                "warnings": ["pdf_encrypted_password_required"],
                "error": "ERR_PDF_ENCRYPTED",
            }
        raw_meta = reader.metadata or {}
        meta: Dict[str, Any] = {}
        for k, v in dict(raw_meta).items():
            if v:
                meta[str(k).lstrip("/").lower()] = str(v)
        pages: List[Dict[str, Any]] = []
        low_text_pages: List[int] = []
        n_pages = len(reader.pages)
        for idx in range(min(n_pages, max_pages)):
            ptxt = reader.pages[idx].extract_text() or ""
            pages.append({"page": idx + 1, "text": ptxt, "method": mod_name})
            if len(ptxt.strip()) < 30:
                low_text_pages.append(idx + 1)
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": n_pages,
            "low_text_pages": low_text_pages,
            "embedded_meta": meta,
            "method": mod_name,
            "warnings": (["pdf_truncated_at_max_pages"] if n_pages > max_pages else []),
            "error": None,
        }
    except Exception as exc:
        return {"error": f"{mod_name}_failed:{exc}", "method": mod_name}


def _extract_pdf_with_pdftotext(path: pathlib.Path) -> Optional[Dict[str, Any]]:
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        return None
    try:
        res = subprocess.run(
            [pdftotext, "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            timeout=30,
        )
        if res.returncode != 0:
            return {"error": f"pdftotext_rc_{res.returncode}:{res.stderr.decode('utf-8', 'ignore')[:200]}", "method": "pdftotext"}
        full = res.stdout.decode("utf-8", errors="replace")
        raw_pages = full.split("\x0c")
        if raw_pages and not raw_pages[-1].strip():
            raw_pages = raw_pages[:-1]
        pages = [{"page": i + 1, "text": p, "method": "pdftotext"} for i, p in enumerate(raw_pages)]
        low_text_pages = [p["page"] for p in pages if len(p["text"].strip()) < 30]
        meta: Dict[str, Any] = {}
        pdfinfo = shutil.which("pdfinfo")
        if pdfinfo:
            ri = subprocess.run([pdfinfo, str(path)], capture_output=True, timeout=15)
            if ri.returncode == 0:
                for line in ri.stdout.decode("utf-8", "ignore").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        if v.strip():
                            meta[k.strip().lower()] = v.strip()
        return {
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
            "page_count": max(len(pages), int(meta.get("pages", len(pages)) or len(pages))) if str(meta.get("pages", "")).isdigit() else len(pages),
            "low_text_pages": low_text_pages,
            "embedded_meta": meta,
            "method": "pdftotext",
            "warnings": [],
            "error": None,
        }
    except Exception as exc:
        return {"error": f"pdftotext_exception:{exc}", "method": "pdftotext"}


def _extract_pdf_pure_python_fallback(path: pathlib.Path) -> Dict[str, Any]:
    """Minimal pure-stdlib PDF metadata & uncompressed stream text extractor."""
    try:
        raw = path.read_bytes()
    except Exception as exc:
        return {"text": "", "pages": [], "page_count": 0, "low_text_pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "warnings": [], "error": str(exc)}

    warnings: List[str] = ["used_pure_python_pdf_fallback"]
    if b"/Encrypt" in raw:
        return {"text": "", "pages": [], "page_count": 0, "low_text_pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "warnings": ["pdf_encrypted_marker"], "error": "ERR_PDF_ENCRYPTED"}

    meta: Dict[str, Any] = {}
    for field in (b"Title", b"Author", b"Subject", b"Creator", b"Producer", b"CreationDate", b"ModDate"):
        m = re.search(rb"/" + field + rb"\s*\(([^)]{1,400})\)", raw)
        if m:
            val = m.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
            meta[field.decode("ascii").lower()] = val.decode("utf-8", errors="replace").strip()

    page_count = len(re.findall(rb"/Type\s*/Page\b", raw))
    # Extract literal text from simple uncompressed BT...ET content streams
    text_chunks: List[str] = []
    # Also try zlib-decompressed streams
    import zlib

    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
        stream_data = m.group(1)
        candidates = [stream_data]
        try:
            candidates.append(zlib.decompress(stream_data))
        except Exception:
            pass
        for cand in candidates:
            if b"BT" in cand and b"ET" in cand:
                lits = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", cand)
                arrs = re.findall(rb"\[(.*?)\]\s*TJ", cand, re.DOTALL)
                parts: List[str] = []
                for lit in lits:
                    parts.append(lit.decode("utf-8", errors="ignore"))
                for arr in arrs:
                    for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr):
                        parts.append(lit.decode("utf-8", errors="ignore"))
                if parts:
                    joined = " ".join(p.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\") for p in parts).strip()
                    if joined:
                        text_chunks.append(joined)
                break

    pages = []
    if text_chunks:
        for i, chunk in enumerate(text_chunks):
            pages.append({"page": i + 1, "text": chunk, "method": "pure_python_pdf"})
    elif page_count > 0:
        for i in range(page_count):
            pages.append({"page": i + 1, "text": "", "method": "pure_python_pdf"})

    low_text = [p["page"] for p in pages if len(p["text"].strip()) < 30]
    return {
        "text": "\n\n".join(p["text"] for p in pages),
        "pages": pages,
        "page_count": max(page_count, len(pages)),
        "low_text_pages": low_text,
        "embedded_meta": meta,
        "method": "pure_python_pdf",
        "warnings": warnings,
        "error": None,
    }


def _ocr_pdf_pages(path: pathlib.Path, page_nums: List[int], max_ocr_pages: int = 8) -> Dict[int, str]:
    """Run pdftoppm + tesseract on scanned/low-text PDF pages when available."""
    pdftoppm = shutil.which("pdftoppm")
    tesseract = shutil.which("tesseract")
    if not (pdftoppm and tesseract) or not page_nums:
        return {}
    ocr_results: Dict[int, str] = {}
    # Check installed tesseract languages
    lang = "eng"
    try:
        lr = subprocess.run([tesseract, "--list-langs"], capture_output=True, timeout=10)
        langs = lr.stdout.decode("utf-8", "ignore") + lr.stderr.decode("utf-8", "ignore")
        if "chi_sim" in langs and "eng" in langs:
            lang = "chi_sim+eng"
    except Exception:
        pass

    with tempfile.TemporaryDirectory(prefix="steward_ocr_") as td:
        for pno in page_nums[:max_ocr_pages]:
            prefix = os.path.join(td, f"p{pno}")
            try:
                r1 = subprocess.run(
                    [pdftoppm, "-png", "-r", "200", "-f", str(pno), "-l", str(pno), str(path), prefix],
                    capture_output=True,
                    timeout=30,
                )
                if r1.returncode != 0:
                    continue
                imgs = sorted(pathlib.Path(td).glob(f"p{pno}*.png"))
                if not imgs:
                    continue
                r2 = subprocess.run(
                    [tesseract, str(imgs[0]), "stdout", "-l", lang],
                    capture_output=True,
                    timeout=45,
                )
                if r2.returncode == 0:
                    txt = r2.stdout.decode("utf-8", errors="replace").strip()
                    if txt:
                        ocr_results[pno] = txt
            except Exception:
                continue
    return ocr_results


def extract_ooxml_text_and_meta(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    """Extract text & core.xml metadata from DOCX/XLSX/PPTX using pure stdlib zipfile+XML."""
    embedded_meta: Dict[str, Any] = {}
    warnings: List[str] = []
    units: List[Dict[str, Any]] = []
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
                paras: List[str] = []
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
                        line = "".join(texts).strip()
                        if line:
                            paras.append(line)
                for i, ptxt in enumerate(paras, 1):
                    units.append({"locator": f"paragraph:{i}", "text": ptxt})

            elif kind == "pptx":
                slide_names = sorted(
                    [n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)],
                    key=lambda s: int(re.search(r"(\d+)", s).group(1)),
                )
                for idx, sn in enumerate(slide_names, 1):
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
                sheet_names = sorted([n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)])
                for sidx, sn in enumerate(sheet_names, 1):
                    root = ET.fromstring(zf.read(sn))
                    rows_out: List[str] = []
                    for row in root.iter():
                        if row.tag.endswith("}row"):
                            vals: List[str] = []
                            for c in row:
                                if not c.tag.endswith("}c"):
                                    continue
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
                                vals.append(val)
                            if any(v.strip() for v in vals):
                                rows_out.append("\t".join(vals))
                    units.append({"locator": f"sheet:{sidx}", "text": "\n".join(rows_out)})

        full_text = "\n\n".join(u["text"] for u in units if u["text"])
        return {
            "text": full_text,
            "units": units,
            "embedded_meta": embedded_meta,
            "method": f"stdlib_ooxml_{kind}",
            "warnings": warnings,
            "error": None,
        }
    except Exception as exc:
        return {
            "text": "",
            "units": [],
            "embedded_meta": embedded_meta,
            "method": f"stdlib_ooxml_{kind}",
            "warnings": warnings,
            "error": f"ooxml_extract_failed:{exc}",
        }


def extract_document_content(path: pathlib.Path, sniff: Dict[str, Any], max_text_bytes: int = 5 * 1024 * 1024) -> Dict[str, Any]:
    """Unified multi-format content + metadata extraction with provenance & OCR cascade."""
    kind = sniff.get("detected_kind", "unknown")
    if sniff.get("is_empty"):
        return {"text": "", "pages": [], "embedded_meta": {}, "method": "none", "warnings": ["empty_file"], "error": None}
    if sniff.get("is_corrupt"):
        return {
            "text": "",
            "pages": [],
            "embedded_meta": {},
            "method": "none",
            "warnings": ["corrupt_file_skipped_extraction"],
            "error": sniff.get("corrupt_reason") or "ERR_CORRUPT_FILE",
        }

    if kind == "pdf":
        res = None
        for fn in (_extract_pdf_with_fitz, _extract_pdf_with_pypdf, _extract_pdf_with_pdftotext):
            cand = fn(path)
            if cand is not None and not cand.get("error"):
                res = cand
                break
            if cand is not None and cand.get("error") == "ERR_PDF_ENCRYPTED":
                res = cand
                break
        if res is None:
            res = _extract_pdf_pure_python_fallback(path)

        # OCR cascade on low-text pages
        low_pages = res.get("low_text_pages") or []
        if low_pages and not res.get("error"):
            ocr_map = _ocr_pdf_pages(path, low_pages)
            if ocr_map:
                res.setdefault("warnings", []).append(f"ocr_applied_pages:{sorted(ocr_map.keys())}")
                for p in res.get("pages", []):
                    if p["page"] in ocr_map:
                        p["text"] = ocr_map[p["page"]]
                        p["method"] = "ocr_tesseract"
                res["text"] = "\n\n".join(p["text"] for p in res.get("pages", []))
                remaining_low = [p["page"] for p in res.get("pages", []) if len(p["text"].strip()) < 30]
                res["low_text_pages"] = remaining_low
            if res.get("low_text_pages"):
                res.setdefault("warnings", []).append(f"scanned_or_low_text_pages:{res['low_text_pages']}")
        return res

    if kind in ("docx", "xlsx", "pptx"):
        return extract_ooxml_text_and_meta(path, kind)

    if kind in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
        try:
            raw = path.read_bytes()
            truncated = False
            if len(raw) > max_text_bytes:
                raw = raw[:max_text_bytes]
                truncated = True
            txt, enc, warnings = decode_bytes_cascade(raw)
            if truncated:
                warnings.append("text_truncated_at_max_bytes")
            return {
                "text": txt,
                "pages": [],
                "embedded_meta": {"encoding": enc},
                "method": f"text_{enc}",
                "warnings": warnings,
                "error": None,
            }
        except Exception as exc:
            return {"text": "", "pages": [], "embedded_meta": {}, "method": "text", "warnings": [], "error": f"{type(exc).__name__}:{exc}"}

    if kind in ("zip", "gzip", "tar"):
        return inspect_archive_safely(path, kind)

    return {
        "text": "",
        "pages": [],
        "embedded_meta": {},
        "method": "binary_metadata_only",
        "warnings": [f"non_text_kind:{kind}"],
        "error": None,
    }


def inspect_archive_safely(path: pathlib.Path, kind: str) -> Dict[str, Any]:
    """Inspect archive members without extracting unsafe traversal entries (zip-slip guard)."""
    members: List[Dict[str, Any]] = []
    unsafe_members: List[str] = []
    warnings: List[str] = []
    try:
        if kind == "zip":
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    name = info.filename
                    norm = pathlib.PurePosixPath(name)
                    if name.startswith("/") or ".." in norm.parts:
                        unsafe_members.append(name)
                    else:
                        members.append({"name": name, "size": info.file_size, "is_dir": info.is_dir()})
        elif kind in ("tar", "gzip"):
            mode = "r:gz" if kind == "gzip" else "r:"
            try:
                with tarfile.open(path, mode) as tf:
                    for m in tf.getmembers():
                        name = m.name
                        norm = pathlib.PurePosixPath(name)
                        if name.startswith("/") or ".." in norm.parts or m.issym() or m.islnk():
                            unsafe_members.append(name)
                        else:
                            members.append({"name": name, "size": m.size, "is_dir": m.isdir()})
            except tarfile.ReadError:
                warnings.append("gzip_not_tar_archive")
    except Exception as exc:
        return {"text": "", "pages": [], "embedded_meta": {}, "method": f"archive_{kind}", "warnings": warnings, "error": f"archive_corrupt:{exc}"}

    if unsafe_members:
        warnings.append(f"ERR_ARCHIVE_UNSAFE_PATHS:{len(unsafe_members)}")
    summary = "\n".join(m["name"] for m in members[:200])
    return {
        "text": summary,
        "pages": [],
        "embedded_meta": {
            "archive_kind": kind,
            "member_count": len(members),
            "unsafe_members": unsafe_members,
            "members_preview": members[:100],
        },
        "method": f"archive_inspect_{kind}",
        "warnings": warnings,
        "error": None,
    }


def safe_extract_archive(path: pathlib.Path, kind: str, dest_dir: pathlib.Path, max_total_bytes: int = 100 * 1024 * 1024) -> Dict[str, Any]:
    """Safely expand zip/tar archive into dest_dir with zip-slip & zip-bomb guards."""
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
        blocked.append({"member": str(path.name), "reason": f"ERR_ARCHIVE_EXTRACT:{exc}"})

    return {"extracted_paths": extracted, "blocked_members": blocked, "total_bytes": total_written}


# ---------------------------------------------------------------------------
# Case Contract & Task Discovery
# ---------------------------------------------------------------------------

def parse_case_and_contract(input_dir: pathlib.Path) -> Dict[str, Any]:
    """Dynamically inspect /input/case.json and /input/task.md for case_id, output_contract, rules."""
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

    # Determine case_id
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

    # Extract output_contract required fields from case.json
    required_fields: List[str] = []
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    if isinstance(contract_raw, dict):
        if isinstance(contract_raw.get("required_fields"), list):
            required_fields.extend(str(x) for x in contract_raw["required_fields"])
        if isinstance(contract_raw.get("required"), list):
            required_fields.extend(str(x) for x in contract_raw["required"])
        if isinstance(contract_raw.get("fields"), dict):
            required_fields.extend(str(k) for k in contract_raw["fields"].keys())
        elif isinstance(contract_raw.get("fields"), list):
            for item in contract_raw["fields"]:
                if isinstance(item, str):
                    required_fields.append(item)
                elif isinstance(item, dict) and item.get("name"):
                    required_fields.append(str(item["name"]))
        if isinstance(contract_raw.get("properties"), dict):
            required_fields.extend(str(k) for k in contract_raw["properties"].keys())
        # If contract_raw is itself a direct field->spec dict
        meta_keys = {"required_fields", "required", "fields", "properties", "format", "type", "description", "files", "artifacts"}
        for k in contract_raw.keys():
            if k not in meta_keys:
                required_fields.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            if isinstance(item, str):
                required_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                required_fields.append(str(item["name"]))

    # Deduplicate preserving order
    seen_f = set()
    clean_fields: List[str] = []
    for f in required_fields:
        if f not in seen_f:
            seen_f.add(f)
            clean_fields.append(f)

    # Extract explicit required output files if specified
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

    # Extract any questions/searches present in case.json
    questions: List[Dict[str, Any]] = []
    for qk in ("questions", "queries", "searches", "qa_tasks"):
        qv = case_data.get(qk)
        if isinstance(qv, list):
            for idx, item in enumerate(qv, 1):
                if isinstance(item, str):
                    questions.append({"question_id": f"Q{idx}", "question": item})
                elif isinstance(item, dict):
                    qtext = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                    qid = str(item.get("question_id") or item.get("id") or f"Q{idx}")
                    questions.append({"question_id": qid, "question": qtext, "raw": item})

    # Extract directory/naming/metadata rules if present
    rules = {
        "directory_rules": case_data.get("directory_rules") or case_data.get("folder_structure") or case_data.get("taxonomy"),
        "naming_rules": case_data.get("naming_rules") or case_data.get("naming_convention"),
        "metadata_fields": case_data.get("metadata_fields") or case_data.get("required_metadata"),
        "retention_policy": case_data.get("retention_policy") or case_data.get("archiving_rules"),
        "permissions_policy": case_data.get("permissions_policy") or case_data.get("access_rules"),
    }

    return {
        "case_id": str(case_id),
        "case_json_present": case_json_path.is_file(),
        "task_md_present": task_md_path.is_file(),
        "case_json": case_data,
        "task_md_excerpt": task_text[:4000],
        "output_contract_raw": contract_raw,
        "output_contract_fields": clean_fields,
        "required_output_files": required_files,
        "questions": questions,
        "rules": rules,
    }


def compute_text_diff_summary(text_old: str, text_new: str, max_hunks: int = 8) -> Dict[str, Any]:
    """Produce concise deterministic structural diff summary between two text versions."""
    lines_old = [ln.strip() for ln in text_old.splitlines() if ln.strip()]
    lines_new = [ln.strip() for ln in text_new.splitlines() if ln.strip()]
    sm = difflib.SequenceMatcher(None, lines_old[:1500], lines_new[:1500])
    ratio = round(sm.ratio(), 4)
    added: List[str] = []
    removed: List[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            for ln in lines_new[j1:j2]:
                if len(added) < max_hunks:
                    added.append(ln[:160])
        if tag in ("delete", "replace"):
            for ln in lines_old[i1:i2]:
                if len(removed) < max_hunks:
                    removed.append(ln[:160])
    return {
        "line_similarity": ratio,
        "old_nonempty_lines": len(lines_old),
        "new_nonempty_lines": len(lines_new),
        "delta_lines": len(lines_new) - len(lines_old),
        "sample_added": added,
        "sample_removed": removed,
    }


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
