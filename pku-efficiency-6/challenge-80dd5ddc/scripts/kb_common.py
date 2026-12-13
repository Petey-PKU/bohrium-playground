#!/usr/bin/env python3
"""Shared pure-stdlib utilities for research-kb-grounded-qa (challenge-80dd5ddc).

Provides zero-dependency coordinate-preserving document extraction (PDF page+
paragraph + OCR cascade, Markdown/TXT/LaTeX section+paragraph+line_range,
CSV/JSON/BibTeX/OOXML row/sheet/slide/key coordinates), magic-byte & permission
auditing, dual-layer deduplication, four-signal version lineage DAG, bilingual
EN/ZH tokenization, and dynamic case.json/task.md question & contract discovery.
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
    (b"SQLite format 3\x00", "application/x-sqlite3", "sqlite"),
]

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
TECH_ID_RE = re.compile(
    r"(?:10\.\d{4,9}/[-._;()/:A-Za-z0-9]+|[A-Z]{2,8}[-_]\d{2,}[A-Za-z0-9_-]*|\b\d+(?:\.\d+)?\s*(?:%|°C|K|eV|meV|nm|μm|um|mm|cm|mg|kg|mL|L|M|mM|μM|Hz|kHz|MHz|GHz|Pa|kPa|MPa|GPa|ms|s|min|h)\b)",
    re.IGNORECASE,
)

EN_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at",
    "from", "as", "is", "are", "was", "were", "be", "been", "being", "that", "this",
    "these", "those", "it", "its", "which", "who", "what", "when", "where", "why",
    "how", "does", "do", "did", "can", "could", "should", "would", "may", "might",
    "has", "have", "had", "not", "no", "but", "if", "then", "than", "into", "about",
    "between", "through", "during", "before", "after", "above", "below", "under",
    "please", "explain", "describe", "list", "provide", "give", "using", "based",
}

ZH_STOPWORDS = {"的", "了", "在", "是", "和", "与", "及", "或", "对", "中", "为", "有", "请", "什么", "哪些", "如何", "是否", "根据", "说明", "列出"}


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
    cli_tools = {
        cmd: shutil.which(cmd)
        for cmd in ("pdftotext", "pdfinfo", "pdftoppm", "tesseract", "soffice", "libreoffice")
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


def normalize_for_match(text: str) -> str:
    """Whitespace & Unicode NFKC normalization for deterministic verbatim quote verification."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_for_identity(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).lower()
    s = re.sub(r"[^\w\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def tokenize_search(text: str) -> List[str]:
    """Bilingual EN/ZH search tokenizer (English words + CJK unigrams & bigrams + technical tokens)."""
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    tokens: List[str] = []
    for m in re.finditer(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*|[\u4e00-\u9fff]+", norm):
        tok = m.group(0)
        if "\u4e00" <= tok[0] <= "\u9fff":
            # Emit both unigrams (for short scientific chars) and bigrams (for precision)
            for ch in tok:
                if ch not in ZH_STOPWORDS:
                    tokens.append(ch)
            for i in range(len(tok) - 1):
                bg = tok[i : i + 2]
                if bg not in ZH_STOPWORDS:
                    tokens.append(bg)
        else:
            if tok not in EN_STOPWORDS and (len(tok) >= 2 or tok.isdigit()):
                tokens.append(tok)
                # Also split compound identifiers like prj-2026 -> prj, 2026
                if any(sep in tok for sep in ("-", "_", "/", ".")):
                    for part in re.split(r"[-_/.]+", tok):
                        if part and part not in EN_STOPWORDS and (len(part) >= 2 or part.isdigit()):
                            tokens.append(part)
    return tokens


def extract_technical_signals(text: str) -> List[str]:
    """Extract high-precision anchors (DOIs, IDs, decimals, numbers+units) for exact matching."""
    out = set()
    norm = unicodedata.normalize("NFKC", text)
    for m in TECH_ID_RE.finditer(norm):
        out.add(re.sub(r"\s+", "", m.group(0)).lower())
    # Only treat decimals (e.g. 148.6) or >=3-digit non-year measurements as standalone numeric anchors
    for m in re.finditer(r"\b\d+\.\d+\b|\b\d{3,}\b", norm):
        val = m.group(0)
        if not re.fullmatch(r"(?:19|20)\d{2}", val):
            out.add(val)
    return sorted(out)


def decode_bytes_cascade(raw: bytes) -> Tuple[str, str, List[str]]:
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

    expected = {".pdf": {"pdf"}, ".docx": {"docx"}, ".xlsx": {"xlsx"}, ".pptx": {"pptx"}, ".zip": {"zip", "zip_empty", "docx", "xlsx", "pptx"}}
    if ext in expected and info["detected_kind"] not in expected[ext]:
        info["extension_mismatch"] = True
        if ext in (".pdf", ".docx", ".xlsx", ".pptx") and info["detected_kind"] in ("html", "text", "binary", "empty"):
            info["is_corrupt"] = True
            info["corrupt_reason"] = f"extension_{ext}_but_content_is_{info['detected_kind']}"
    return info


# ---------------------------------------------------------------------------
# Coordinate-Preserving Structural Chunk Extraction
# ---------------------------------------------------------------------------

def _split_paragraphs_from_page(page_text: str, max_chunk_chars: int = 1200) -> List[str]:
    """Split a PDF page's text into clean logical paragraphs with bounded length."""
    if not page_text or not page_text.strip():
        return []
    raw_paras = re.split(r"\n\s*\n+", page_text.strip())
    paras: List[str] = []
    for rp in raw_paras:
        cleaned = rp.strip()
        if not cleaned:
            continue
        if len(cleaned) <= max_chunk_chars:
            paras.append(cleaned)
        else:
            # Split long unbroken blocks cleanly along line boundaries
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


def _extract_pdf_pages_cascade(path: pathlib.Path, max_pages: int = 80) -> Dict[str, Any]:
    """Extract PDF page-by-page with automatic OCR fallback for low-text pages."""
    res: Optional[Dict[str, Any]] = None

    # 1. PyMuPDF (fitz)
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        if doc.needs_pass:
            return {"pages": [], "embedded_meta": {}, "method": "fitz", "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {k.lower(): v for k, v in (doc.metadata or {}).items() if v}
        pages = []
        for idx in range(min(len(doc), max_pages)):
            pages.append({"page": idx + 1, "text": doc[idx].get_text("text") or "", "method": "fitz", "ocr_derived": False})
        doc.close()
        res = {"pages": pages, "embedded_meta": meta, "method": "fitz", "warnings": [], "error": None}
    except Exception:
        pass

    # 2. pypdf / PyPDF2
    if res is None:
        for mod_name in ("pypdf", "PyPDF2"):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(str(path))
                if getattr(reader, "is_encrypted", False):
                    return {"pages": [], "embedded_meta": {}, "method": mod_name, "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
                meta = {str(k).lstrip("/").lower(): str(v) for k, v in dict(reader.metadata or {}).items() if v}
                pages = []
                for idx in range(min(len(reader.pages), max_pages)):
                    pages.append({"page": idx + 1, "text": reader.pages[idx].extract_text() or "", "method": mod_name, "ocr_derived": False})
                res = {"pages": pages, "embedded_meta": meta, "method": mod_name, "warnings": [], "error": None}
                break
            except Exception:
                continue

    # 3. pdftotext CLI
    if res is None and shutil.which("pdftotext"):
        try:
            proc = subprocess.run([shutil.which("pdftotext"), "-enc", "UTF-8", str(path), "-"], capture_output=True, timeout=30)
            if proc.returncode == 0:
                full = proc.stdout.decode("utf-8", errors="replace")
                raw_pages = full.split("\x0c")
                if raw_pages and not raw_pages[-1].strip():
                    raw_pages = raw_pages[:-1]
                pages = [{"page": i + 1, "text": p, "method": "pdftotext", "ocr_derived": False} for i, p in enumerate(raw_pages)]
                res = {"pages": pages, "embedded_meta": {}, "method": "pdftotext", "warnings": [], "error": None}
        except Exception:
            pass

    # 4. Pure Python PDF fallback
    if res is None:
        raw = path.read_bytes()
        if b"/Encrypt" in raw:
            return {"pages": [], "embedded_meta": {}, "method": "pure_python_pdf", "warnings": ["pdf_encrypted"], "error": "ERR_PDF_ENCRYPTED"}
        meta = {}
        for field in (b"Title", b"Author", b"Subject", b"CreationDate", b"ModDate"):
            m = re.search(rb"/" + field + rb"\s*\(([^)]{1,400})\)", raw)
            if m:
                meta[field.decode("ascii").lower()] = m.group(1).decode("utf-8", errors="replace").strip()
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
                        txt = " ".join(p.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\") for p in parts).strip()
                        if txt:
                            chunks.append(txt)
                    break
        pages = [{"page": i + 1, "text": c, "method": "pure_python_pdf", "ocr_derived": False} for i, c in enumerate(chunks)]
        if not pages and page_count > 0:
            pages = [{"page": i + 1, "text": "", "method": "pure_python_pdf", "ocr_derived": False} for i in range(page_count)]
        res = {"pages": pages, "embedded_meta": meta, "method": "pure_python_pdf", "warnings": ["used_pure_python_pdf_fallback"], "error": None}

    # Automatic OCR cascade on low-text pages
    low_pages = [p["page"] for p in res["pages"] if len(p["text"].strip()) < 30]
    pdftoppm, tesseract = shutil.which("pdftoppm"), shutil.which("tesseract")
    if low_pages and pdftoppm and tesseract:
        lang = "eng"
        try:
            lr = subprocess.run([tesseract, "--list-langs"], capture_output=True, timeout=10)
            ls = lr.stdout.decode("utf-8", "ignore") + lr.stderr.decode("utf-8", "ignore")
            if "chi_sim" in ls and "eng" in ls:
                lang = "chi_sim+eng"
        except Exception:
            pass
        with tempfile.TemporaryDirectory(prefix="kb_ocr_") as td:
            for pno in low_pages[:8]:
                pref = os.path.join(td, f"p{pno}")
                try:
                    r1 = subprocess.run([pdftoppm, "-png", "-r", "200", "-f", str(pno), "-l", str(pno), str(path), pref], capture_output=True, timeout=30)
                    imgs = sorted(pathlib.Path(td).glob(f"p{pno}*.png")) if r1.returncode == 0 else []
                    if imgs:
                        r2 = subprocess.run([tesseract, str(imgs[0]), "stdout", "-l", lang], capture_output=True, timeout=45)
                        if r2.returncode == 0 and r2.stdout.decode("utf-8", "ignore").strip():
                            for p in res["pages"]:
                                if p["page"] == pno:
                                    p["text"] = r2.stdout.decode("utf-8", errors="replace").strip()
                                    p["method"] = "ocr_tesseract"
                                    p["ocr_derived"] = True
                except Exception:
                    continue
    still_low = [p["page"] for p in res["pages"] if len(p["text"].strip()) < 30]
    if still_low:
        res["warnings"].append(f"scanned_or_low_text_pages:{still_low}")
    return res


def extract_coordinate_chunks(path: pathlib.Path, sniff: Dict[str, Any], file_id: str, rel_path: str) -> Dict[str, Any]:
    """Extract structured chunks with exact file/page/section/paragraph/line coordinates."""
    kind = sniff.get("detected_kind", "unknown")
    if sniff.get("is_empty"):
        return {"full_text": "", "chunks": [], "embedded_meta": {}, "method": "none", "warnings": ["empty_file"], "error": None}
    if sniff.get("is_corrupt"):
        return {"full_text": "", "chunks": [], "embedded_meta": {}, "method": "none", "warnings": ["corrupt_file"], "error": sniff.get("corrupt_reason") or "ERR_CORRUPT_FILE"}

    chunks: List[Dict[str, Any]] = []

    if kind == "pdf":
        pdf_res = _extract_pdf_pages_cascade(path)
        if pdf_res.get("error"):
            return {"full_text": "", "chunks": [], "embedded_meta": pdf_res.get("embedded_meta", {}), "method": pdf_res.get("method"), "warnings": pdf_res.get("warnings", []), "error": pdf_res["error"]}
        cidx = 0
        for p in pdf_res["pages"]:
            paras = _split_paragraphs_from_page(p["text"])
            for pidx, ptxt in enumerate(paras, 1):
                cidx += 1
                chunks.append({
                    "chunk_id": f"{file_id}:P{p['page']}:Para{pidx}",
                    "file_id": file_id,
                    "rel_path": rel_path,
                    "page": p["page"],
                    "section": None,
                    "paragraph_index": pidx,
                    "line_range": None,
                    "locator": f"page:{p['page']}, paragraph:{pidx}",
                    "extraction_method": p["method"],
                    "ocr_derived": p.get("ocr_derived", False),
                    "text": ptxt,
                })
        full_text = "\n\n".join(p["text"] for p in pdf_res["pages"])
        return {"full_text": full_text, "chunks": chunks, "embedded_meta": pdf_res["embedded_meta"], "method": pdf_res["method"], "warnings": pdf_res["warnings"], "error": None}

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
                                    "chunk_id": f"{file_id}:Para{pidx}",
                                    "file_id": file_id,
                                    "rel_path": rel_path,
                                    "page": None,
                                    "section": None,
                                    "paragraph_index": pidx,
                                    "line_range": None,
                                    "locator": f"paragraph:{pidx}",
                                    "extraction_method": "stdlib_ooxml_docx",
                                    "ocr_derived": False,
                                    "text": txt,
                                })
                elif kind == "pptx":
                    slides = sorted([n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)], key=lambda s: int(re.search(r"(\d+)", s).group(1)))
                    for sidx, sn in enumerate(slides, 1):
                        root = ET.fromstring(zf.read(sn))
                        txt = "\n".join(t.text.strip() for t in root.iter() if t.tag.endswith("}t") and t.text and t.text.strip())
                        if txt:
                            chunks.append({
                                "chunk_id": f"{file_id}:Slide{sidx}",
                                "file_id": file_id,
                                "rel_path": rel_path,
                                "page": sidx,
                                "section": f"Slide {sidx}",
                                "paragraph_index": 1,
                                "line_range": None,
                                "locator": f"slide:{sidx}",
                                "extraction_method": "stdlib_ooxml_pptx",
                                "ocr_derived": False,
                                "text": txt,
                            })
                elif kind == "xlsx":
                    shared: List[str] = []
                    if "xl/sharedStrings.xml" in names:
                        sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                        for si in sr.iter():
                            if si.tag.endswith("}si"):
                                shared.append("".join(t.text for t in si.iter() if t.tag.endswith("}t") and t.text))
                    sheets = sorted([n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)])
                    for sidx, sn in enumerate(sheets, 1):
                        root = ET.fromstring(zf.read(sn))
                        rnum = 0
                        header = ""
                        for row in root.iter():
                            if row.tag.endswith("}row"):
                                rnum += 1
                                vals = []
                                for c in row:
                                    if not c.tag.endswith("}c"):
                                        continue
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
                                    vals.append(v)
                                row_txt = " | ".join(vals).strip()
                                if not row_txt:
                                    continue
                                if rnum == 1:
                                    header = row_txt
                                chunks.append({
                                    "chunk_id": f"{file_id}:S{sidx}:R{rnum}",
                                    "file_id": file_id,
                                    "rel_path": rel_path,
                                    "page": None,
                                    "section": f"Sheet {sidx}",
                                    "paragraph_index": rnum,
                                    "line_range": f"R{rnum}",
                                    "locator": f"sheet:{sidx}, row:{rnum}",
                                    "extraction_method": "stdlib_ooxml_xlsx",
                                    "ocr_derived": False,
                                    "text": f"{header}\n{row_txt}" if (rnum > 1 and header) else row_txt,
                                })
            return {"full_text": "\n\n".join(c["text"] for c in chunks), "chunks": chunks, "embedded_meta": embedded_meta, "method": f"stdlib_ooxml_{kind}", "warnings": [], "error": None}
        except Exception as exc:
            return {"full_text": "", "chunks": [], "embedded_meta": embedded_meta, "method": f"stdlib_ooxml_{kind}", "warnings": [], "error": f"ooxml_error:{exc}"}

    if kind in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
        try:
            raw = path.read_bytes()
            txt, enc, warnings = decode_bytes_cascade(raw[:5 * 1024 * 1024])
            lines = txt.splitlines()

            if kind in ("csv", "tsv"):
                delim = "\t" if kind == "tsv" else ","
                header_line = lines[0] if lines else ""
                for lno, ln in enumerate(lines[1:], 2):
                    if not ln.strip():
                        continue
                    chunks.append({
                        "chunk_id": f"{file_id}:Row{lno}",
                        "file_id": file_id,
                        "rel_path": rel_path,
                        "page": None,
                        "section": "table",
                        "paragraph_index": lno - 1,
                        "line_range": f"L{lno}-L{lno}",
                        "locator": f"row:{lno}, line:{lno}",
                        "extraction_method": f"text_{enc}",
                        "ocr_derived": False,
                        "text": f"{header_line}\n{ln}" if header_line else ln,
                    })
            else:
                # Line-accurate section + paragraph chunking for Markdown, TXT, LaTeX, JSON, BibTeX
                current_section: Optional[str] = None
                pidx = 0
                buf: List[str] = []
                start_ln = 1

                def flush(end_ln: int) -> None:
                    nonlocal pidx, buf
                    joined = "\n".join(buf).strip()
                    if joined:
                        pidx += 1
                        loc_parts = []
                        if current_section:
                            loc_parts.append(f"section:{current_section}")
                        loc_parts.append(f"paragraph:{pidx}")
                        loc_parts.append(f"lines:L{start_ln}-L{end_ln}")
                        chunks.append({
                            "chunk_id": f"{file_id}:Para{pidx}:L{start_ln}-{end_ln}",
                            "file_id": file_id,
                            "rel_path": rel_path,
                            "page": None,
                            "section": current_section,
                            "paragraph_index": pidx,
                            "line_range": f"L{start_ln}-L{end_ln}",
                            "locator": ", ".join(loc_parts),
                            "extraction_method": f"text_{enc}",
                            "ocr_derived": False,
                            "text": joined,
                        })
                    buf = []

                for idx_l, ln in enumerate(lines, 1):
                    s_ln = ln.strip()
                    # Detect Markdown or LaTeX headings
                    m_md = re.match(r"^(#{1,6})\s+(.+)$", s_ln)
                    m_tex = re.match(r"^\\(?:sub)*section\*?\{([^}]+)\}", s_ln)
                    if m_md or m_tex:
                        if buf:
                            flush(idx_l - 1)
                        current_section = (m_md.group(2) if m_md else m_tex.group(1)).strip()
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

            return {"full_text": txt, "chunks": chunks, "embedded_meta": {"encoding": enc}, "method": f"text_{enc}", "warnings": warnings, "error": None}
        except Exception as exc:
            return {"full_text": "", "chunks": [], "embedded_meta": {}, "method": "text", "warnings": [], "error": f"{type(exc).__name__}:{exc}"}

    return {"full_text": "", "chunks": [], "embedded_meta": {}, "method": "non_text_binary", "warnings": [f"non_text_kind:{kind}"], "error": None}


# ---------------------------------------------------------------------------
# Case Contract & Question Discovery
# ---------------------------------------------------------------------------

def parse_qa_case_and_questions(input_dir: pathlib.Path) -> Dict[str, Any]:
    """Discover case_id, output_contract fields, and all QA questions from case.json & task.md."""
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

    # Extract output_contract required fields
    required_fields: List[str] = []
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    if isinstance(contract_raw, dict):
        for list_k in ("required_fields", "required"):
            if isinstance(contract_raw.get(list_k), list):
                required_fields.extend(str(x) for x in contract_raw[list_k])
        for dict_k in ("fields", "properties"):
            if isinstance(contract_raw.get(dict_k), dict):
                required_fields.extend(str(k) for k in contract_raw[dict_k].keys())
            elif isinstance(contract_raw.get(dict_k), list):
                for item in contract_raw[dict_k]:
                    if isinstance(item, str):
                        required_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        required_fields.append(str(item["name"]))
        meta_keys = {"required_fields", "required", "fields", "properties", "format", "type", "description", "files", "artifacts"}
        for k in contract_raw.keys():
            if k not in meta_keys:
                required_fields.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            required_fields.append(str(item["name"]) if isinstance(item, dict) and item.get("name") else str(item))

    clean_fields = list(dict.fromkeys(required_fields))

    # Extract questions from case.json first
    questions: List[Dict[str, Any]] = []
    seen_q: Set[str] = set()

    def add_q(qid: str, qtext: str, source: str, extra: Optional[Dict[str, Any]] = None) -> None:
        qt = qtext.strip()
        if not qt or qt.lower() in seen_q:
            return
        seen_q.add(qt.lower())
        questions.append({"question_id": qid, "question": qt, "source": source, "extra": extra or {}})

    for qk in ("questions", "queries", "qa_tasks", "searches", "search_queries", "prompts"):
        qv = case_data.get(qk)
        if isinstance(qv, list):
            for idx, item in enumerate(qv, 1):
                if isinstance(item, str):
                    add_q(f"Q{idx}", item, f"case.json:{qk}")
                elif isinstance(item, dict):
                    qt = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                    qid = str(item.get("question_id") or item.get("id") or f"Q{idx}")
                    add_q(qid, str(qt), f"case.json:{qk}", item)

    # Also check companion questions.json / queries.json in input_dir
    for qfile in ("questions.json", "queries.json", "qa_questions.json"):
        qp = input_dir / qfile
        if qp.is_file():
            try:
                qobj = json.loads(qp.read_text(encoding="utf-8", errors="replace"))
                qlist = qobj if isinstance(qobj, list) else (qobj.get("questions") or qobj.get("queries") or [])
                for idx, item in enumerate(qlist, 1):
                    if isinstance(item, str):
                        add_q(f"Q{len(questions)+1}", item, qfile)
                    elif isinstance(item, dict):
                        qt = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                        qid = str(item.get("question_id") or item.get("id") or f"Q{len(questions)+1}")
                        add_q(qid, str(qt), qfile, item)
            except Exception:
                pass

    # Fallback: parse explicit numbered or bulleted questions in task.md if none found in JSON
    if not questions and task_text:
        for m in re.finditer(r"(?:^|\n)\s*(?:[-*]\s+|(?:Q\d+|问题\s*\d+|\d+[.)、])\s*[:：]?\s*)([^\n]{8,300}[？?])", task_text):
            add_q(f"Q{len(questions)+1}", m.group(1), "task.md:regex")

    return {
        "case_id": str(case_id),
        "case_json": case_data,
        "task_md_excerpt": task_text[:4000],
        "output_contract_fields": clean_fields,
        "questions": questions,
    }


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
