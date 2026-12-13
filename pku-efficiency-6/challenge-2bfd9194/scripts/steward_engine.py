#!/usr/bin/env python3
"""Stage-1 deterministic engine for research-library-steward (challenge-2bfd9194).

Performs read-only inventory, permission/symlink/corruption auditing, multi-format
content & metadata extraction (with field-level provenance), dual-layer content
deduplication, four-signal version lineage DAG construction, non-destructive
directory materialization with post-copy SHA-256 verification, long-term archive
handover artifacts, early honest result.json, and a concise LLM review digest.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import stat
import sys
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib_common import (  # noqa: E402
    ADMIN_DIRECTIVE_RE,
    ADMIN_NOTE_NAME_RE,
    DATE_ISO_RE,
    DOI_RE,
    PROJECT_ID_RE,
    VERSION_TOKEN_RE,
    YEAR_RE,
    append_jsonl,
    compute_text_diff_summary,
    detect_available_tools,
    extract_document_content,
    jaccard_similarity,
    normalize_text_for_identity,
    parse_case_and_contract,
    safe_extract_archive,
    safe_filename_component,
    sha256_file,
    sha256_text,
    sniff_file_type,
    tokenize_bilingual,
    utc_now_iso,
    write_json,
)


CONTROL_FILENAMES = {"case.json", "task.md"}
CONTROL_DIRS = {"environment", "__pycache__", ".git"}


# ---------------------------------------------------------------------------
# Phase 1: Read-Only Inventory & Permission Audit
# ---------------------------------------------------------------------------

def inventory_input_tree(
    input_dir: pathlib.Path,
    work_dir: pathlib.Path,
    op_log: pathlib.Path,
    expand_archives: bool = True,
) -> Dict[str, Any]:
    """Walk input_dir safely with lstat, recording unreadable dirs, symlinks, empty dirs."""
    records: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    empty_dirs: List[str] = []
    control_files: List[str] = []
    visited_real_dirs: Set[str] = set()
    file_counter = 0

    def add_exception(
        code: str,
        rel_path: str,
        reason: str,
        severity: str = "warning",
        recovery: str = "",
        file_id: Optional[str] = None,
    ) -> None:
        rec = {
            "error_code": code,
            "file_id": file_id,
            "path": rel_path,
            "severity": severity,
            "reason": reason,
            "recovery_action": recovery,
            "recorded_at": utc_now_iso(),
        }
        exceptions.append(rec)
        append_jsonl(op_log, {"event": "exception", **rec})

    def scan_directory(current: pathlib.Path, rel_prefix: str = "", origin_archive: Optional[str] = None) -> None:
        nonlocal file_counter
        try:
            real = str(current.resolve())
        except Exception:
            real = str(current)
        if real in visited_real_dirs:
            add_exception(
                "ERR_CYCLIC_SYMLINK",
                rel_prefix or ".",
                f"Directory cycle detected pointing to {real}",
                severity="error",
                recovery="Break symlink cycle before re-ingesting.",
            )
            return
        visited_real_dirs.add(real)

        try:
            entries = sorted(os.listdir(current))
        except PermissionError as exc:
            add_exception(
                "ERR_PERMISSION_DENIED",
                rel_prefix or ".",
                f"Cannot list directory: {exc}",
                severity="error",
                recovery=f"Grant read+execute permission (chmod u+rx) on '{rel_prefix or '.'}' and re-run.",
            )
            return
        except OSError as exc:
            add_exception(
                "ERR_IO_READ",
                rel_prefix or ".",
                f"Cannot read directory: {exc}",
                severity="error",
                recovery="Inspect filesystem health and retry.",
            )
            return

        if not entries and rel_prefix:
            empty_dirs.append(rel_prefix)
            add_exception(
                "ERR_EMPTY_DIR",
                rel_prefix,
                "Directory contains no files or subdirectories.",
                severity="info",
                recovery="Confirm whether empty directory was intentional; omitted from canonical payload tree and recorded in manifest.",
            )
            return

        for name in entries:
            if name in (".DS_Store", "Thumbs.db"):
                continue
            full = current / name
            rel = f"{rel_prefix}/{name}" if rel_prefix else name

            # Skip top-level Harbor control files from managed document corpus
            if not rel_prefix and origin_archive is None:
                if name in CONTROL_FILENAMES:
                    control_files.append(rel)
                    continue
                if name in CONTROL_DIRS and full.is_dir():
                    control_files.append(rel + "/")
                    continue

            try:
                lst = os.lstat(full)
            except OSError as exc:
                add_exception(
                    "ERR_LSTAT_FAILED",
                    rel,
                    f"lstat failed: {exc}",
                    severity="error",
                    recovery="Verify file permissions and filesystem mount.",
                )
                continue

            mode_oct = oct(stat.S_IMODE(lst.st_mode))
            is_symlink = stat.S_ISLNK(lst.st_mode)
            symlink_target = os.readlink(full) if is_symlink else None

            if is_symlink:
                if not full.exists():
                    file_counter += 1
                    fid = f"F{file_counter:04d}"
                    records.append({
                        "file_id": fid,
                        "rel_path": rel,
                        "abs_path": str(full),
                        "filename": name,
                        "origin_archive": origin_archive,
                        "is_symlink": True,
                        "symlink_target": symlink_target,
                        "permissions_octal": mode_oct,
                        "readable": False,
                        "size_bytes": 0,
                        "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                        "sha256": None,
                        "sniff": {"extension": full.suffix.lower(), "detected_kind": "broken_symlink", "detected_mime": "inode/symlink", "is_corrupt": True, "corrupt_reason": "broken_symlink", "extension_mismatch": False, "is_empty": False},
                        "disposition_hint": "skipped_broken_symlink",
                    })
                    add_exception(
                        "ERR_BROKEN_SYMLINK",
                        rel,
                        f"Symlink target does not exist: {symlink_target}",
                        severity="error",
                        recovery=f"Restore missing target '{symlink_target}' or update symlink.",
                        file_id=fid,
                    )
                    continue
                if full.is_dir():
                    scan_directory(full, rel, origin_archive=origin_archive)
                    continue

            if stat.S_ISDIR(lst.st_mode):
                scan_directory(full, rel, origin_archive=origin_archive)
                continue

            if not stat.S_ISREG(lst.st_mode) and not (is_symlink and full.is_file()):
                add_exception(
                    "ERR_NON_REGULAR_FILE",
                    rel,
                    f"Unsupported special filesystem entry (mode={mode_oct})",
                    severity="warning",
                    recovery="Replace special node with a regular file if archival is required.",
                )
                continue

            file_counter += 1
            fid = f"F{file_counter:04d}"
            try:
                st = full.stat()
                size_bytes = st.st_size
                mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")
            except OSError as exc:
                size_bytes = lst.st_size
                mtime_iso = dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")
                add_exception("ERR_STAT_FAILED", rel, str(exc), severity="error", file_id=fid)

            digest, hash_err = sha256_file(full)
            readable = hash_err is None
            if not readable:
                records.append({
                    "file_id": fid,
                    "rel_path": rel,
                    "abs_path": str(full),
                    "filename": name,
                    "origin_archive": origin_archive,
                    "is_symlink": is_symlink,
                    "symlink_target": symlink_target,
                    "permissions_octal": mode_oct,
                    "readable": False,
                    "size_bytes": size_bytes,
                    "mtime_iso": mtime_iso,
                    "sha256": None,
                    "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "detected_mime": "application/octet-stream", "is_corrupt": False, "corrupt_reason": None, "extension_mismatch": False, "is_empty": False},
                    "disposition_hint": "skipped_unreadable",
                })
                add_exception(
                    "ERR_PERMISSION_DENIED" if "PermissionError" in str(hash_err) else "ERR_IO_READ",
                    rel,
                    f"Cannot read file bytes: {hash_err}",
                    severity="error",
                    recovery=f"Grant read permission (chmod u+r) on '{rel}' and re-run ingestion.",
                    file_id=fid,
                )
                continue

            sniff = sniff_file_type(full)
            rec = {
                "file_id": fid,
                "rel_path": rel,
                "abs_path": str(full),
                "filename": name,
                "origin_archive": origin_archive,
                "is_symlink": is_symlink,
                "symlink_target": symlink_target,
                "permissions_octal": mode_oct,
                "readable": True,
                "size_bytes": size_bytes,
                "mtime_iso": mtime_iso,
                "sha256": digest,
                "sniff": sniff,
                "disposition_hint": "normal",
            }
            records.append(rec)
            append_jsonl(op_log, {"event": "discovered", "file_id": fid, "rel_path": rel, "sha256": digest, "kind": sniff["detected_kind"], "size_bytes": size_bytes})

            if sniff.get("is_empty"):
                add_exception(
                    "ERR_EMPTY_FILE",
                    rel,
                    "Zero-byte empty file.",
                    severity="warning",
                    recovery="Verify whether original transfer/export was interrupted; quarantined for inspection.",
                    file_id=fid,
                )
            if sniff.get("extension_mismatch"):
                add_exception(
                    "ERR_EXTENSION_MISMATCH",
                    rel,
                    f"File extension '{sniff['extension']}' contradicts detected content kind '{sniff['detected_kind']}'.",
                    severity="warning",
                    recovery="Inspect file origin; do not trust extension label blindly.",
                    file_id=fid,
                )
            if sniff.get("is_corrupt"):
                add_exception(
                    "ERR_CORRUPT_FILE",
                    rel,
                    f"File failed integrity/structural check: {sniff.get('corrupt_reason')}",
                    severity="error",
                    recovery="Obtain uncorrupted source copy and verify SHA-256 before re-ingesting.",
                    file_id=fid,
                )

            # Safe archive expansion (only 1 level deep, non-OOXML archives)
            if expand_archives and origin_archive is None and sniff["detected_kind"] in ("zip", "tar", "gzip") and not sniff.get("is_corrupt"):
                arch_dest = work_dir / "extracted_archives" / f"{fid}_{digest[:10]}"
                ext_res = safe_extract_archive(full, sniff["detected_kind"], arch_dest)
                for blk in ext_res.get("blocked_members", []):
                    add_exception(
                        "ERR_ARCHIVE_UNSAFE",
                        f"{rel}::{blk['member']}",
                        blk["reason"],
                        severity="error",
                        recovery="Inspect archive for path traversal or unsafe symlinks; blocked member was NOT extracted.",
                        file_id=fid,
                    )
                if ext_res.get("extracted_paths"):
                    append_jsonl(op_log, {"event": "archive_expanded", "file_id": fid, "rel_path": rel, "extracted_count": len(ext_res["extracted_paths"])})
                    scan_directory(arch_dest, rel_prefix=f"{rel}::extracted", origin_archive=rel)

    scan_directory(input_dir)
    return {
        "records": records,
        "exceptions": exceptions,
        "empty_dirs": empty_dirs,
        "control_files": control_files,
    }


# ---------------------------------------------------------------------------
# Phase 2: Content Extraction & Provenance-Tagged Metadata
# ---------------------------------------------------------------------------

def _classify_doc_type(rec: Dict[str, Any], text: str) -> Tuple[str, str]:
    """Classify document type based on actual kind & content (never filename alone)."""
    kind = rec["sniff"]["detected_kind"]
    name = rec["filename"]
    if not rec["readable"] or rec["sniff"].get("is_corrupt") or rec["sniff"].get("is_empty"):
        return "quarantine", "content_integrity_check"
    if kind in ("zip", "tar", "gzip"):
        return "archive_source", "magic_bytes"
    if kind in ("png", "jpeg", "gif", "tiff", "svg"):
        return "figures_and_images", "magic_bytes"
    if kind in ("csv", "tsv", "xlsx", "sqlite"):
        # Check if it's a metadata catalog vs experimental data
        low_head = text[:1200].lower()
        if any(k in low_head for k in ("author", "title", "doi", "filename", "alias", "version_status", "citation")):
            return "metadata_and_tables", "content_header_inspection"
        return "datasets_and_tables", "magic_bytes_and_content"
    if kind == "bibtex":
        return "bibliography", "content_bibtex_syntax"
    if kind in ("markdown", "text", "json", "yaml"):
        dir_hits = len(ADMIN_DIRECTIVE_RE.findall(text[:5000]))
        strong_name = bool(re.search(r"(admin|changelog|version[_ -]?note|errata|workorder|manifest|handover|版本说明|变更记录)", name, re.IGNORECASE))
        if dir_hits >= 2 or (strong_name and dir_hits >= 1):
            return "admin_notes_and_manifests", "content_directive_detection"
    if kind in ("pdf", "docx", "latex"):
        return "manuscripts_and_reports", "magic_bytes_and_content"
    if kind == "pptx":
        return "presentations", "magic_bytes"
    if kind in ("json", "yaml", "xml"):
        return "structured_records", "magic_bytes"
    return "documents_and_notes", "content_text_fallback"


def _extract_companion_metadata(records: List[Dict[str, Any]], texts: Dict[str, str]) -> Dict[str, List[Dict[str, Any]]]:
    """Parse companion CSV/JSON/BibTeX tables to index external metadata claims with provenance."""
    by_key: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for rec in records:
        if not rec["readable"] or rec["sniff"].get("is_corrupt"):
            continue
        fid = rec["file_id"]
        kind = rec["sniff"]["detected_kind"]
        txt = texts.get(fid, "")
        if not txt.strip():
            continue

        if kind in ("csv", "tsv"):
            delim = "\t" if kind == "tsv" else ","
            try:
                reader = csv.DictReader(txt.splitlines(), delimiter=delim)
                for ridx, row in enumerate(reader, 2):
                    if not isinstance(row, dict):
                        continue
                    clean = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items() if k}
                    keys_to_index = set()
                    for fk in ("filename", "file", "file_name", "path", "rel_path", "alias", "aliases", "doc_id", "id", "doi", "title"):
                        val = clean.get(fk, "")
                        if val:
                            for part in re.split(r"[;,|]", val):
                                p = part.strip().lower()
                                if p:
                                    keys_to_index.add(p)
                                    keys_to_index.add(pathlib.PurePosixPath(p).name)
                    for k in keys_to_index:
                        by_key[k].append({
                            "source_file": rec["rel_path"],
                            "source_locator": f"row:{ridx}",
                            "method": f"companion_{kind}",
                            "fields": clean,
                        })
            except Exception:
                pass

        elif kind == "json":
            try:
                obj = json.loads(txt)
                items: List[Tuple[str, Dict[str, Any]]] = []
                if isinstance(obj, list):
                    for i, it in enumerate(obj):
                        if isinstance(it, dict):
                            items.append((f"item[{i}]", it))
                elif isinstance(obj, dict):
                    for list_k in ("documents", "files", "records", "items", "entries", "library", "metadata"):
                        if isinstance(obj.get(list_k), list):
                            for i, it in enumerate(obj[list_k]):
                                if isinstance(it, dict):
                                    items.append((f"{list_k}[{i}]", it))
                    if not items and any(k in obj for k in ("title", "filename", "file", "doi", "authors")):
                        items.append(("root", obj))
                for loc, it in items:
                    clean = {str(k).strip().lower(): v for k, v in it.items()}
                    keys_to_index = set()
                    for fk in ("filename", "file", "file_name", "path", "rel_path", "alias", "aliases", "doc_id", "id", "doi", "title"):
                        val = clean.get(fk)
                        vals = val if isinstance(val, list) else ([val] if val else [])
                        for v in vals:
                            s = str(v).strip().lower()
                            if s:
                                keys_to_index.add(s)
                                keys_to_index.add(pathlib.PurePosixPath(s).name)
                    for k in keys_to_index:
                        by_key[k].append({
                            "source_file": rec["rel_path"],
                            "source_locator": loc,
                            "method": "companion_json",
                            "fields": clean,
                        })
            except Exception:
                pass

        elif kind == "bibtex":
            for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,(.*?)\n\}", txt, re.DOTALL):
                citekey = m.group(2).strip()
                body = m.group(3)
                fields: Dict[str, str] = {"citekey": citekey, "entry_type": m.group(1).lower()}
                for fm in re.finditer(r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))", body):
                    k = fm.group(1).lower()
                    v = (fm.group(2) or fm.group(3) or fm.group(4) or "").strip()
                    fields[k] = re.sub(r"\s+", " ", v)
                for idx_k in (citekey.lower(), fields.get("doi", "").lower(), fields.get("file", "").lower(), fields.get("title", "").lower()):
                    if idx_k:
                        by_key[idx_k].append({
                            "source_file": rec["rel_path"],
                            "source_locator": f"bibtex:@{citekey}",
                            "method": "companion_bibtex",
                            "fields": fields,
                        })

    return by_key


def _extract_provenance_metadata(
    rec: Dict[str, Any],
    ext: Dict[str, Any],
    companion_index: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Extract metadata fields with strict provenance and ZERO guessing from filenames."""
    text = ext.get("text") or ""
    emb = ext.get("embedded_meta") or {}
    rel_path = rec["rel_path"]
    filename = rec["filename"]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    def field_obj(val: Any, src_file: str, locator: str, method: str, confidence: str = "high") -> Dict[str, Any]:
        return {
            "value": val,
            "source_file": src_file,
            "source_locator": locator,
            "method": method,
            "confidence": confidence,
        }

    def missing_obj(reason: str) -> Dict[str, Any]:
        return {
            "value": None,
            "source_file": None,
            "source_locator": None,
            "method": None,
            "confidence": "none",
            "missing_reason": reason,
        }

    fields: Dict[str, Dict[str, Any]] = {}
    conflicts: List[Dict[str, Any]] = []

    # 1. Title (from actual content / embedded metadata, NEVER invented from filename)
    title_val = None
    if emb.get("title") and len(str(emb["title"]).strip()) >= 3:
        title_val = field_obj(str(emb["title"]).strip(), rel_path, "embedded_metadata:title", f"{ext.get('method')}_meta", "high")
    if title_val is None and lines:
        # Markdown H1, LaTeX \title, explicit Title: header, or first substantive non-meta line
        m_tex = re.search(r"\\title\{([^}]{3,300})\}", text[:3000])
        m_kv = re.search(r"(?:^|\n)\s*(?:Title|标题|题目)\s*[:：]\s*(.{3,240})", text[:2000], re.IGNORECASE)
        m_h1 = re.search(r"(?:^|\n)\s*#\s+(.{3,240})", text[:2000])
        if m_tex:
            title_val = field_obj(m_tex.group(1).strip(), rel_path, "content:latex_title", "content_regex", "high")
        elif m_kv:
            title_val = field_obj(m_kv.group(1).strip(), rel_path, "content:title_field", "content_regex", "high")
        elif m_h1:
            title_val = field_obj(m_h1.group(1).strip(), rel_path, "content:markdown_h1", "content_regex", "high")
        else:
            for idx_ln, ln in enumerate(lines[:10], 1):
                if 5 <= len(ln) <= 220 and not ln.startswith(("---", "===", "{", "[", "http", "doi:", "10.")):
                    title_val = field_obj(ln, rel_path, f"content:nonempty_line:{idx_ln}", "content_first_heading", "medium")
                    break
    fields["title"] = title_val or missing_obj("No title found in embedded metadata or readable text content.")

    # 2. Authors
    auth_val = None
    for ak in ("author", "creator", "authors"):
        if emb.get(ak) and len(str(emb[ak]).strip()) >= 2:
            auth_val = field_obj(str(emb[ak]).strip(), rel_path, f"embedded_metadata:{ak}", f"{ext.get('method')}_meta", "high")
            break
    if auth_val is None and text:
        m_a = re.search(r"(?:^|\n)\s*(?:Authors?|作者|By|Owner|负责人)\s*[:：]\s*(.{2,240})", text[:3000], re.IGNORECASE)
        m_tex_a = re.search(r"\\author\{([^}]{2,300})\}", text[:3000])
        if m_tex_a:
            auth_val = field_obj(m_tex_a.group(1).strip(), rel_path, "content:latex_author", "content_regex", "high")
        elif m_a:
            auth_val = field_obj(m_a.group(1).strip(), rel_path, "content:author_field", "content_regex", "high")
    fields["authors"] = auth_val or missing_obj("No author metadata found in file properties or document header.")

    # 3. DOI / Identifier
    m_doi = DOI_RE.search(text[:10000])
    if m_doi:
        fields["doi"] = field_obj(m_doi.group(1).rstrip(".,;)"), rel_path, "content:doi_match", "content_regex", "high")
    else:
        fields["doi"] = missing_obj("No DOI present in readable content.")

    # 4. Date / Year
    date_val = None
    year_val = None
    m_d = re.search(r"(?:^|\n)\s*(?:Date|Updated|Revised|日期|修订日期|更新日期)\s*[:：]\s*([^\n]{4,60})", text[:3000], re.IGNORECASE)
    if m_d:
        date_val = field_obj(m_d.group(1).strip(), rel_path, "content:date_field", "content_regex", "high")
        ym = YEAR_RE.search(m_d.group(1))
        if ym:
            year_val = field_obj(ym.group(1), rel_path, "content:date_field", "content_regex", "high")
    if date_val is None:
        m_iso = DATE_ISO_RE.search(text[:4000])
        if m_iso:
            date_val = field_obj(m_iso.group(1), rel_path, "content:iso_date", "content_regex", "medium")
            year_val = field_obj(m_iso.group(1)[:4], rel_path, "content:iso_date", "content_regex", "medium")
    if date_val is None:
        for dk in ("moddate", "creationdate", "modified", "created"):
            if emb.get(dk):
                raw_d = str(emb[dk])
                ym = YEAR_RE.search(raw_d)
                date_val = field_obj(raw_d, rel_path, f"embedded_metadata:{dk}", f"{ext.get('method')}_meta", "medium")
                if ym and year_val is None:
                    year_val = field_obj(ym.group(1), rel_path, f"embedded_metadata:{dk}", f"{ext.get('method')}_meta", "medium")
                break
    fields["document_date"] = date_val or missing_obj("No explicit date found inside file content or embedded metadata.")
    fields["year"] = year_val or missing_obj("No publication/document year found in content or embedded metadata.")

    # 5. Project ID & Internal Version Label
    m_prj = PROJECT_ID_RE.search(text[:5000])
    fields["project_id"] = (
        field_obj(m_prj.group(1), rel_path, "content:project_id_pattern", "content_regex", "high")
        if m_prj
        else missing_obj("No project identifier found inside document content.")
    )

    m_ver = re.search(
        r"(?:^|\n)\s*(?:Version|Rev(?:ision)?|版本|修订版)\s*[:：]?\s*([Vv]?\d+(?:\.\d+)*(?:\s*[-–(]?[A-Za-z\u4e00-\u9fff0-9_]{0,20}\)?)?)",
        text[:3500],
        re.IGNORECASE,
    )
    if m_ver:
        fields["internal_version"] = field_obj(m_ver.group(1).strip(), rel_path, "content:version_header", "content_regex", "high")
    else:
        fields["internal_version"] = missing_obj("No explicit version marker found inside document content.")

    # 6. Cross-check companion metadata tables (supplement missing fields & flag conflicts!)
    lookup_keys = {rel_path.lower(), filename.lower()}
    if fields["doi"]["value"]:
        lookup_keys.add(str(fields["doi"]["value"]).lower())
    if fields["title"]["value"]:
        lookup_keys.add(str(fields["title"]["value"]).lower())

    companion_hits: List[Dict[str, Any]] = []
    seen_hits = set()
    for lk in lookup_keys:
        for hit in companion_index.get(lk, []):
            sig = (hit["source_file"], hit["source_locator"])
            if sig not in seen_hits and hit["source_file"] != rel_path:
                seen_hits.add(sig)
                companion_hits.append(hit)

    field_aliases = {
        "title": ("title", "doc_title", "标题"),
        "authors": ("authors", "author", "creator", "作者"),
        "year": ("year", "pub_year", "年份"),
        "doi": ("doi",),
        "project_id": ("project_id", "project", "grant", "项目号"),
        "internal_version": ("version", "version_label", "rev", "版本"),
        "access_scope": ("access", "access_scope", "permission", "visibility", "权限"),
        "retention_policy": ("retention", "retention_policy", "preservation", "保存期限"),
        "instrument_or_source": ("instrument", "source", "origin", "provenance", "仪器", "来源"),
    }

    for target_field, cand_keys in field_aliases.items():
        if target_field not in fields:
            fields[target_field] = missing_obj(f"Not present in file content for '{target_field}'.")
        for hit in companion_hits:
            hf = hit["fields"]
            for ck in cand_keys:
                val = hf.get(ck)
                if val is not None and str(val).strip():
                    sval = str(val).strip()
                    if fields[target_field]["value"] is None:
                        fields[target_field] = field_obj(sval, hit["source_file"], hit["source_locator"], hit["method"], "medium")
                    else:
                        # Compare normalized values; actual document content beats erroneous label!
                        cur_norm = normalize_text_for_identity(str(fields[target_field]["value"]))
                        new_norm = normalize_text_for_identity(sval)
                        if cur_norm and new_norm and cur_norm != new_norm and cur_norm not in new_norm and new_norm not in cur_norm:
                            conflicts.append({
                                "field": target_field,
                                "primary_value": fields[target_field]["value"],
                                "primary_source": f"{fields[target_field]['source_file']}@{fields[target_field]['source_locator']}",
                                "conflicting_value": sval,
                                "conflicting_source": f"{hit['source_file']}@{hit['source_locator']}",
                                "resolution": "kept_actual_document_content_over_companion_label",
                            })
                    break

    doc_type, doc_type_method = _classify_doc_type(rec, text)
    fields["doc_type"] = field_obj(doc_type, rel_path, "sniff+content", doc_type_method, "high")

    return {
        "fields": fields,
        "conflicts": conflicts,
        "companion_matches": [{"source_file": h["source_file"], "source_locator": h["source_locator"]} for h in companion_hits],
    }


# ---------------------------------------------------------------------------
# Phase 3: Dual-Layer Deduplication & Four-Signal Version Lineage DAG
# ---------------------------------------------------------------------------

def _normalize_family_stem(filename: str) -> str:
    stem = pathlib.PurePosixPath(filename).stem
    stem = unicodedata.normalize("NFKC", stem).lower()
    # Strip common version / copy / date / backup suffixes for candidate family grouping
    stem = re.sub(r"[\s_\-.]*(?:v|ver|version|rev|revision|r)\s*\d+(?:\.\d+)*", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:final|draft|copy|backup|bak|old|new|latest|revised|updated|fixed|clean|signed|approved|obsolete|deprecated|副本|备份|旧版|新版|定稿|草稿|修订)", "", stem)
    stem = re.sub(r"[\s_\-.]*\(\d+\)$", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}", "", stem)
    stem = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", stem).strip("_")
    return stem or "unnamed"


def _parse_version_tuple(val: Optional[str]) -> Optional[Tuple[int, ...]]:
    if not val:
        return None
    m = VERSION_TOKEN_RE.search(val)
    if not m:
        m2 = re.search(r"(\d+(?:\.\d+)*)", val)
        if not m2:
            return None
        num_str = m2.group(1)
    else:
        num_str = m.group(1) or m.group(2)
    try:
        return tuple(int(p) for p in num_str.split("."))
    except Exception:
        return None


def _extract_admin_directives(records: List[Dict[str, Any]], texts: Dict[str, str]) -> List[Dict[str, Any]]:
    """Scan administrative notes & manifests for explicit supersession, alias, and status directives."""
    directives: List[Dict[str, Any]] = []
    all_names = {r["filename"]: r["file_id"] for r in records}
    all_rels = {r["rel_path"]: r["file_id"] for r in records}
    # Sort longest names first to avoid partial match
    name_candidates = sorted(set(list(all_names.keys()) + list(all_rels.keys())), key=len, reverse=True)

    for rec in records:
        if not rec["readable"] or rec["sniff"].get("is_corrupt"):
            continue
        fid = rec["file_id"]
        txt = texts.get(fid, "")
        if not txt.strip():
            continue
        is_note = bool(ADMIN_NOTE_NAME_RE.search(rec["filename"]) or len(ADMIN_DIRECTIVE_RE.findall(txt[:5000])) >= 2)
        if not is_note:
            continue

        for line_no, line in enumerate(txt.splitlines(), 1):
            ln = line.strip()
            if not ln or len(ln) > 600:
                continue
            if not ADMIN_DIRECTIVE_RE.search(ln):
                continue
            mentioned: List[Tuple[int, str, str]] = []
            used_spans: List[Tuple[int, int]] = []
            for cand in name_candidates:
                if len(cand) < 4:
                    continue
                pos = ln.find(cand)
                if pos != -1:
                    span = (pos, pos + len(cand))
                    if not any(not (span[1] <= u[0] or span[0] >= u[1]) for u in used_spans):
                        used_spans.append(span)
                        target_fid = all_rels.get(cand) or all_names.get(cand)
                        if target_fid and target_fid != fid:
                            mentioned.append((pos, cand, target_fid))
            mentioned.sort(key=lambda x: x[0])
            if not mentioned:
                continue

            low = ln.lower()
            relation = "note_mention"
            ordered_pair: Optional[Tuple[str, str]] = None  # (newer_or_canonical, older_or_alias)

            if len(mentioned) >= 2:
                f1, f2 = mentioned[0][2], mentioned[1][2]
                if re.search(r"(superseded\s+by|replaced\s+by|被.*?(?:替代|取代|覆盖))", low):
                    relation = "supersedes"
                    ordered_pair = (f2, f1)
                elif re.search(r"(supersede[sd]?|replace[sd]?|替代|取代|覆盖)", low):
                    relation = "supersedes"
                    ordered_pair = (f1, f2)
                elif re.search(r"(alias|same\s+as|renamed\s+from|duplicate\s+of|别名|副本|改名自|原名)", low):
                    relation = "alias_of"
                    ordered_pair = (f1, f2)
            elif len(mentioned) == 1:
                f1 = mentioned[0][2]
                if re.search(r"(obsolete|deprecated|retracted|do\s+not\s+use|作废|废弃|淘汰|停用)", low):
                    relation = "mark_obsolete"
                    ordered_pair = (f1, f1)
                elif re.search(r"(canonical|authoritative|current|latest\s+approved|现行|权威|正式定稿)", low):
                    relation = "mark_canonical"
                    ordered_pair = (f1, f1)

            directives.append({
                "source_file": rec["rel_path"],
                "source_file_id": fid,
                "line_no": line_no,
                "excerpt": ln[:300],
                "relation": relation,
                "mentioned_files": [{"name": m[1], "file_id": m[2]} for m in mentioned],
                "ordered_pair": list(ordered_pair) if ordered_pair else None,
            })

    return directives


def build_dedup_and_version_lineage(
    records: List[Dict[str, Any]],
    texts: Dict[str, str],
    metadata_map: Dict[str, Dict[str, Any]],
    op_log: pathlib.Path,
) -> Dict[str, Any]:
    """Build exact-hash dupes, content-normalized aliases, and 4-signal version DAG."""
    by_id = {r["file_id"]: r for r in records}
    admin_directives = _extract_admin_directives(records, texts)

    # Compute normalized text hash & bilingual token sets
    norm_text_hash: Dict[str, Optional[str]] = {}
    token_map: Dict[str, List[str]] = {}
    for r in records:
        fid = r["file_id"]
        t = texts.get(fid, "")
        nt = normalize_text_for_identity(t)
        norm_text_hash[fid] = sha256_text(nt) if len(nt) >= 40 else None
        token_map[fid] = tokenize_bilingual(t[:20000]) if len(nt) >= 40 else []

    # Step A: Exact SHA-256 duplicate groups
    sha_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        if r["readable"] and r["sha256"] and not r["sniff"].get("is_empty") and not r["sniff"].get("is_corrupt"):
            sha_groups[r["sha256"]].append(r["file_id"])

    exact_duplicate_groups: List[Dict[str, Any]] = []
    exact_dup_of: Dict[str, str] = {}

    def _canon_path_priority(fid: str) -> Tuple[int, int, str]:
        r = by_id[fid]
        low = r["rel_path"].lower()
        pen = 0
        if any(k in low for k in ("backup", "copy", "old", "tmp", "dup", "副本", "备份", "(1)", "(2)")):
            pen += 2
        if r.get("origin_archive"):
            pen += 1
        return (pen, len(r["rel_path"]), r["rel_path"])

    for digest, fids in sorted(sha_groups.items()):
        if len(fids) > 1:
            ordered = sorted(fids, key=_canon_path_priority)
            primary = ordered[0]
            dups = ordered[1:]
            for d in dups:
                exact_dup_of[d] = primary
            exact_duplicate_groups.append({
                "sha256": digest,
                "canonical_representative": primary,
                "duplicates": dups,
                "paths": [by_id[x]["rel_path"] for x in ordered],
            })

    # Step B: Content-normalized equivalent aliases (different bytes, identical normalized text)
    nt_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fid = r["file_id"]
        if fid in exact_dup_of:
            continue
        nth = norm_text_hash.get(fid)
        if nth:
            nt_groups[nth].append(fid)

    content_equivalent_groups: List[Dict[str, Any]] = []
    content_alias_of: Dict[str, str] = {}
    for nth, fids in sorted(nt_groups.items()):
        if len(fids) > 1:
            ordered = sorted(fids, key=_canon_path_priority)
            primary = ordered[0]
            aliases = ordered[1:]
            for a in aliases:
                content_alias_of[a] = primary
            content_equivalent_groups.append({
                "normalized_text_sha256": nth,
                "primary": primary,
                "aliases": aliases,
                "paths": [by_id[x]["rel_path"] for x in ordered],
            })

    # Step C: Union-Find document family clustering (excluding quarantined/unreadable/admin notes)
    parent: Dict[str, str] = {r["file_id"]: r["file_id"] for r in records}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    for d, p in exact_dup_of.items():
        union(d, p)
    for a, p in content_alias_of.items():
        union(a, p)

    # Union via explicit admin directives (supersedes / alias_of)
    for dir_item in admin_directives:
        if dir_item["relation"] in ("supersedes", "alias_of") and dir_item["ordered_pair"]:
            a, b = dir_item["ordered_pair"]
            if a in by_id and b in by_id:
                union(a, b)

    # Eligible readable non-corrupt non-archive files for semantic/stem/DOI family clustering
    eligible = [
        r["file_id"]
        for r in records
        if r["readable"]
        and not r["sniff"].get("is_corrupt")
        and not r["sniff"].get("is_empty")
        and r["sniff"]["detected_kind"] not in ("zip", "tar", "gzip")
        and metadata_map[r["file_id"]]["fields"]["doc_type"]["value"] != "admin_notes_and_manifests"
    ]

    for i in range(len(eligible)):
        for j in range(i + 1, len(eligible)):
            fa, fb = eligible[i], eligible[j]
            if find(fa) == find(fb):
                continue
            ma = metadata_map[fa]["fields"]
            mb = metadata_map[fb]["fields"]

            # Shared DOI
            doi_a, doi_b = ma["doi"]["value"], mb["doi"]["value"]
            if doi_a and doi_b and str(doi_a).lower() == str(doi_b).lower():
                union(fa, fb)
                continue

            # Shared normalized title (>= 12 chars)
            ta = normalize_text_for_identity(str(ma["title"]["value"] or ""))
            tb = normalize_text_for_identity(str(mb["title"]["value"] or ""))
            if len(ta) >= 12 and ta == tb:
                union(fa, fb)
                continue

            # Content Jaccard similarity >= 0.42 (strong evidence of same document across revisions/aliases)
            sim = jaccard_similarity(token_map.get(fa, []), token_map.get(fb, []))
            if sim >= 0.42:
                union(fa, fb)
                continue

            # Normalized stem match + moderate similarity (or non-text same extension)
            sa = _normalize_family_stem(by_id[fa]["filename"])
            sb = _normalize_family_stem(by_id[fb]["filename"])
            if len(sa) >= 4 and sa == sb:
                if (not token_map.get(fa) and not token_map.get(fb)) or sim >= 0.18:
                    union(fa, fb)

    # Group families
    fam_members: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fam_members[find(r["file_id"])].append(r["file_id"])

    # Step D: 4-Signal Version Adjudication within each family
    families_out: List[Dict[str, Any]] = []
    file_version_info: Dict[str, Dict[str, Any]] = {}
    warnings: List[Dict[str, Any]] = []

    # Index admin marks
    admin_supersedes: List[Tuple[str, str, Dict[str, Any]]] = []
    admin_obsolete: Set[str] = set()
    admin_canonical: Set[str] = set()
    for d in admin_directives:
        if d["relation"] == "supersedes" and d["ordered_pair"]:
            admin_supersedes.append((d["ordered_pair"][0], d["ordered_pair"][1], d))
        elif d["relation"] == "mark_obsolete" and d["ordered_pair"]:
            admin_obsolete.add(d["ordered_pair"][0])
        elif d["relation"] == "mark_canonical" and d["ordered_pair"]:
            admin_canonical.add(d["ordered_pair"][0])

    fam_idx = 0
    for root_fid in sorted(fam_members.keys()):
        members = sorted(fam_members[root_fid])
        fam_idx += 1
        family_id = f"FAM-{fam_idx:03d}"

        # Quarantine/unreadable check for singletons
        substantive = [m for m in members if m not in exact_dup_of and m not in content_alias_of]
        edges: List[Dict[str, Any]] = []

        # Record exact-dup & content-alias edges
        for m in members:
            if m in exact_dup_of:
                edges.append({
                    "from_id": exact_dup_of[m],
                    "to_id": m,
                    "relation": "exact_duplicate_of",
                    "signals": ["sha256_byte_identity"],
                })
            elif m in content_alias_of:
                edges.append({
                    "from_id": content_alias_of[m],
                    "to_id": m,
                    "relation": "content_alias_of",
                    "signals": ["normalized_text_sha256_identity"],
                })

        # Score each substantive member across 4 signals
        scores: Dict[str, Dict[str, Any]] = {}
        for m in substantive:
            r = by_id[m]
            mf = metadata_map[m]["fields"]
            p1 = 0
            if m in admin_canonical:
                p1 += 10
            if m in admin_obsolete:
                p1 -= 10
            for newer, older, _ in admin_supersedes:
                if newer == m and older in members:
                    p1 += 8
                if older == m and newer in members:
                    p1 -= 8

            internal_ver = _parse_version_tuple(mf["internal_version"]["value"])
            doc_date = str(mf["document_date"]["value"] or "")
            fname_ver = _parse_version_tuple(r["filename"])
            fname_low = r["filename"].lower()
            is_draft = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1500] + " " + fname_low), re.IGNORECASE))
            is_fname_final = bool(re.search(r"(final|latest|定稿|最新)", fname_low))

            scores[m] = {
                "p1_admin_score": p1,
                "p2_internal_version": internal_ver,
                "p2_doc_date": doc_date,
                "p2_is_draft": is_draft,
                "p4_filename_version": fname_ver,
                "p4_filename_final_hint": is_fname_final,
                "p4_mtime": r["mtime_iso"],
            }

        # Determine ranking among substantive members (P1 > P2 > P3/size > P4)
        def _rank_key(fid: str) -> Tuple[Any, ...]:
            sc = scores[fid]
            iv = sc["p2_internal_version"] or (0,)
            fv = sc["p4_filename_version"] or (0,)
            # P1 admin > P2 non-draft > P2 internal version > P2 doc_date > P4 filename version > P4 mtime
            return (
                sc["p1_admin_score"],
                0 if sc["p2_is_draft"] else 1,
                iv,
                sc["p2_doc_date"],
                fv,
                sc["p4_mtime"],
            )

        ranked_sub = sorted(substantive, key=_rank_key, reverse=True)
        canonical_id = ranked_sub[0] if ranked_sub else members[0]

        # Detect filename-vs-content/admin contradictions & fork conflicts
        fork_conflict = False
        if len(ranked_sub) >= 2:
            top, second = ranked_sub[0], ranked_sub[1]
            # Check if second claims "final" or higher filename version while losing on P1/P2!
            if (scores[second]["p4_filename_final_hint"] and not scores[top]["p4_filename_final_hint"]) or (
                scores[second]["p4_filename_version"]
                and scores[top]["p4_filename_version"]
                and scores[second]["p4_filename_version"] > scores[top]["p4_filename_version"]
            ):
                warnings.append({
                    "warning_code": "WARN_FILENAME_CONTRADICTS_CONTENT",
                    "family_id": family_id,
                    "canonical_file": by_id[top]["rel_path"],
                    "misleading_file": by_id[second]["rel_path"],
                    "detail": "Filename hints (e.g. 'final' or higher filename version) contradict higher-priority administrative notes or internal content markers.",
                })

            # Detect fork conflict: no P1 admin directive, identical internal version & date, distinct substantial edits
            if (
                scores[top]["p1_admin_score"] == scores[second]["p1_admin_score"] == 0
                and scores[top]["p2_internal_version"] == scores[second]["p2_internal_version"]
                and scores[top]["p2_doc_date"] == scores[second]["p2_doc_date"]
                and scores[top]["p2_is_draft"] == scores[second]["p2_is_draft"]
                and scores[top]["p4_filename_version"] == scores[second]["p4_filename_version"]
            ):
                diff_ts = compute_text_diff_summary(texts.get(second, ""), texts.get(top, ""))
                if diff_ts["sample_added"] and diff_ts["sample_removed"]:
                    fork_conflict = True
                    edges.append({
                        "from_id": top,
                        "to_id": second,
                        "relation": "fork_conflict_with",
                        "signals": ["divergent_edits_no_authoritative_tiebreaker"],
                        "diff_summary": diff_ts,
                    })

            # Build supersedes chain for non-conflicting older substantive revisions
            if not fork_conflict:
                for idx_r in range(len(ranked_sub) - 1):
                    newer_id = ranked_sub[idx_r]
                    older_id = ranked_sub[idx_r + 1]
                    sigs: List[str] = []
                    for an, ao, adir in admin_supersedes:
                        if an == newer_id and ao == older_id:
                            sigs.append(f"P1_admin_note:{adir['source_file']}#L{adir['line_no']}")
                    if scores[newer_id]["p2_internal_version"] != scores[older_id]["p2_internal_version"]:
                        sigs.append("P2_internal_version")
                    if scores[newer_id]["p2_doc_date"] != scores[older_id]["p2_doc_date"]:
                        sigs.append("P2_internal_date")
                    if scores[newer_id]["p4_filename_version"] != scores[older_id]["p4_filename_version"]:
                        sigs.append("P4_filename_version")
                    if not sigs:
                        sigs.append("P4_mtime_fallback")
                    diff_sum = compute_text_diff_summary(texts.get(older_id, ""), texts.get(newer_id, ""))
                    edges.append({
                        "from_id": newer_id,
                        "to_id": older_id,
                        "relation": "supersedes",
                        "signals": sigs,
                        "diff_summary": diff_sum,
                    })

        # Assign per-file version_status
        for m in members:
            r = by_id[m]
            if not r["readable"] or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
                vstatus = "quarantined_or_unreadable"
                sup_by = None
            elif m in exact_dup_of:
                vstatus = "exact_duplicate_alias"
                sup_by = exact_dup_of[m]
            elif m in content_alias_of:
                vstatus = "content_equivalent_alias"
                sup_by = content_alias_of[m]
            elif fork_conflict and m in ranked_sub[:2]:
                vstatus = "fork_conflict"
                sup_by = None
            elif m == canonical_id:
                vstatus = "canonical_current"
                sup_by = None
            elif scores.get(m, {}).get("p2_is_draft"):
                vstatus = "draft_or_preprint"
                sup_by = canonical_id
            else:
                vstatus = "superseded"
                # find immediate superseder
                sup_by = next((e["from_id"] for e in edges if e["relation"] == "supersedes" and e["to_id"] == m), canonical_id)

            file_version_info[m] = {
                "family_id": family_id,
                "version_status": vstatus,
                "canonical_file_id": canonical_id,
                "superseded_by": sup_by,
                "signals": scores.get(m),
            }

        families_out.append({
            "family_id": family_id,
            "canonical_file_id": canonical_id,
            "canonical_path": by_id[canonical_id]["rel_path"],
            "member_count": len(members),
            "members": [
                {
                    "file_id": m,
                    "rel_path": by_id[m]["rel_path"],
                    "sha256_prefix": (by_id[m]["sha256"] or "")[:12],
                    "version_status": file_version_info[m]["version_status"],
                    "superseded_by": file_version_info[m]["superseded_by"],
                }
                for m in members
            ],
            "fork_conflict": fork_conflict,
            "edges": edges,
        })

    append_jsonl(op_log, {
        "event": "lineage_built",
        "family_count": len(families_out),
        "exact_duplicate_groups": len(exact_duplicate_groups),
        "content_equivalent_groups": len(content_equivalent_groups),
        "admin_directives_found": len(admin_directives),
        "warnings_count": len(warnings),
    })

    return {
        "families": families_out,
        "file_version_info": file_version_info,
        "exact_duplicate_groups": exact_duplicate_groups,
        "content_equivalent_groups": content_equivalent_groups,
        "admin_directives": admin_directives,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Phase 4: Non-Destructive Materialization & Archive Handover
# ---------------------------------------------------------------------------

def materialize_library(
    records: List[Dict[str, Any]],
    metadata_map: Dict[str, Dict[str, Any]],
    lineage: Dict[str, Any],
    output_dir: pathlib.Path,
    op_log: pathlib.Path,
) -> Dict[str, Any]:
    """Copy files non-destructively into normalized directory tree with post-copy SHA-256 checks."""
    lib_root = output_dir / "library"
    if lib_root.exists():
        shutil.rmtree(lib_root)
    lib_root.mkdir(parents=True, exist_ok=True)

    used_targets: Set[str] = set()
    placements: List[Dict[str, Any]] = []
    sha256_lines: List[str] = []
    copy_exceptions: List[Dict[str, Any]] = []

    def unique_target(rel_dir: pathlib.Path, filename: str, sha_prefix: str) -> pathlib.Path:
        stem = safe_filename_component(pathlib.PurePosixPath(filename).stem)
        ext = pathlib.PurePosixPath(filename).suffix.lower()
        cand = rel_dir / f"{stem}{ext}"
        if str(cand) not in used_targets:
            used_targets.add(str(cand))
            return cand
        cand2 = rel_dir / f"{stem}__{sha_prefix}{ext}"
        idx = 2
        while str(cand2) in used_targets:
            cand2 = rel_dir / f"{stem}__{sha_prefix}_{idx}{ext}"
            idx += 1
        used_targets.add(str(cand2))
        copy_exceptions.append({
            "error_code": "ERR_NAME_COLLISION",
            "path": filename,
            "severity": "info",
            "reason": f"Normalized basename collision resolved safely via hash disambiguator -> {cand2}",
            "recovery_action": "No data lost; both files preserved without overwrite.",
            "recorded_at": utc_now_iso(),
        })
        return cand2

    counts = defaultdict(int)

    for r in records:
        fid = r["file_id"]
        vinfo = lineage["file_version_info"][fid]
        vstatus = vinfo["version_status"]
        fam_id = vinfo["family_id"]
        doc_type = metadata_map[fid]["fields"]["doc_type"]["value"] or "documents_and_notes"
        sha_pref = (r["sha256"] or "nohash")[:8]

        if not r["readable"]:
            disposition = "skipped_with_reason"
            counts[disposition] += 1
            placements.append({
                "file_id": fid,
                "source_rel_path": r["rel_path"],
                "disposition": disposition,
                "target_rel_path": None,
                "source_sha256": None,
                "target_sha256": None,
                "hash_verified": False,
                "version_status": vstatus,
                "reason": r.get("disposition_hint") or "unreadable",
            })
            continue

        if vstatus == "quarantined_or_unreadable" or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
            target_rel = unique_target(pathlib.Path("quarantine"), r["filename"], sha_pref)
            disposition = "quarantined"
        elif vstatus == "exact_duplicate_alias":
            # Write deterministic alias pointer JSON instead of duplicating payload bytes
            alias_dir = pathlib.Path("duplicates_aliases") / fam_id
            target_rel = unique_target(alias_dir, r["filename"] + ".alias.json", sha_pref)
            target_abs = lib_root / target_rel
            target_abs.parent.mkdir(parents=True, exist_ok=True)
            pointer = {
                "alias_file_id": fid,
                "original_source_path": r["rel_path"],
                "sha256": r["sha256"],
                "canonical_file_id": vinfo["canonical_file_id"],
                "superseded_by": vinfo["superseded_by"],
                "relation": "exact_duplicate_alias",
                "recorded_at": utc_now_iso(),
            }
            write_json(target_abs, pointer)
            disposition = "deduplicated_alias"
            counts[disposition] += 1
            placements.append({
                "file_id": fid,
                "source_rel_path": r["rel_path"],
                "disposition": disposition,
                "target_rel_path": f"library/{target_rel.as_posix()}",
                "source_sha256": r["sha256"],
                "target_sha256": r["sha256"],
                "hash_verified": True,
                "version_status": vstatus,
                "reason": f"Exact byte duplicate of {vinfo['superseded_by']}; preserved via alias pointer.",
            })
            append_jsonl(op_log, {"event": "deduplicated_alias", "file_id": fid, "source": r["rel_path"], "pointer": f"library/{target_rel.as_posix()}"})
            continue
        elif doc_type == "admin_notes_and_manifests":
            target_rel = unique_target(pathlib.Path("admin_notes"), r["filename"], sha_pref)
            disposition = "ingested"
        elif vstatus in ("superseded", "draft_or_preprint", "content_equivalent_alias"):
            target_rel = unique_target(pathlib.Path("versions_archive") / fam_id, f"{vstatus}__{r['filename']}", sha_pref)
            disposition = "ingested"
        elif vstatus == "fork_conflict":
            target_rel = unique_target(pathlib.Path("conflicts_review") / fam_id, r["filename"], sha_pref)
            disposition = "ingested"
        else:
            target_rel = unique_target(pathlib.Path("canonical") / safe_filename_component(doc_type), r["filename"], sha_pref)
            disposition = "ingested"

        target_abs = lib_root / target_rel
        target_abs.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(r["abs_path"], target_abs)
            # Ensure copied file is readable for verification
            try:
                os.chmod(target_abs, max(0o644, stat.S_IMODE(target_abs.stat().st_mode)))
            except OSError:
                pass
            post_sha, post_err = sha256_file(target_abs)
            verified = (post_err is None) and (post_sha == r["sha256"])
            if not verified:
                copy_exceptions.append({
                    "error_code": "ERR_HASH_MISMATCH",
                    "file_id": fid,
                    "path": r["rel_path"],
                    "severity": "critical",
                    "reason": f"Post-copy SHA-256 mismatch: expected={r['sha256']} actual={post_sha} err={post_err}",
                    "recovery_action": "Re-copy file and verify storage integrity.",
                    "recorded_at": utc_now_iso(),
                })
            else:
                sha256_lines.append(f"{post_sha}  library/{target_rel.as_posix()}")

            if disposition == "quarantined":
                sidecar = target_abs.with_name(target_abs.name + ".quarantine.json")
                write_json(sidecar, {
                    "file_id": fid,
                    "source_rel_path": r["rel_path"],
                    "sha256": post_sha,
                    "sniff": r["sniff"],
                    "recorded_at": utc_now_iso(),
                })

            counts[disposition] += 1
            placements.append({
                "file_id": fid,
                "source_rel_path": r["rel_path"],
                "disposition": disposition,
                "target_rel_path": f"library/{target_rel.as_posix()}",
                "source_sha256": r["sha256"],
                "target_sha256": post_sha,
                "hash_verified": verified,
                "version_status": vstatus,
                "reason": None,
            })
            append_jsonl(op_log, {
                "event": "materialized",
                "file_id": fid,
                "disposition": disposition,
                "source": r["rel_path"],
                "target": f"library/{target_rel.as_posix()}",
                "sha256": post_sha,
                "hash_verified": verified,
            })
        except OSError as exc:
            disposition = "skipped_with_reason"
            counts[disposition] += 1
            code = "ERR_DISK_SPACE" if getattr(exc, "errno", None) == 28 else "ERR_COPY_FAILED"
            copy_exceptions.append({
                "error_code": code,
                "file_id": fid,
                "path": r["rel_path"],
                "severity": "error",
                "reason": f"Copy failed: {exc}",
                "recovery_action": "Check available disk space and target permissions, then re-run.",
                "recorded_at": utc_now_iso(),
            })
            placements.append({
                "file_id": fid,
                "source_rel_path": r["rel_path"],
                "disposition": disposition,
                "target_rel_path": None,
                "source_sha256": r["sha256"],
                "target_sha256": None,
                "hash_verified": False,
                "version_status": vstatus,
                "reason": str(exc),
            })

    # Write SHA256SUMS.txt
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(sorted(sha256_lines)) + ("\n" if sha256_lines else ""), encoding="utf-8")

    # Build directory_tree.txt
    tree_lines = ["library/"]
    for p in sorted(lib_root.rglob("*")):
        rel = p.relative_to(lib_root)
        indent = "  " * len(rel.parts)
        suffix = "/" if p.is_dir() else f"  ({p.stat().st_size} B)"
        tree_lines.append(f"{indent}{rel.name}{suffix}")
    (output_dir / "directory_tree.txt").write_text("\n".join(tree_lines) + "\n", encoding="utf-8")

    return {
        "placements": placements,
        "counts": dict(counts),
        "copy_exceptions": copy_exceptions,
        "sha256_count": len(sha256_lines),
    }


# ---------------------------------------------------------------------------
# Output Assembly & LLM Review Digest
# ---------------------------------------------------------------------------

def write_metadata_catalog_csv(path: pathlib.Path, rows: List[Dict[str, Any]]) -> None:
    cols = [
        "file_id", "source_rel_path", "target_rel_path", "disposition", "detected_kind",
        "size_bytes", "permissions_octal", "sha256", "family_id", "version_status",
        "superseded_by", "doc_type", "title", "title_source", "authors", "authors_source",
        "year", "document_date", "doi", "project_id", "internal_version",
        "access_scope", "retention_policy",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def build_llm_review_digest(
    contract: Dict[str, Any],
    records: List[Dict[str, Any]],
    texts: Dict[str, str],
    metadata_map: Dict[str, Dict[str, Any]],
    lineage: Dict[str, Any],
    exceptions: List[Dict[str, Any]],
    mat: Dict[str, Any],
) -> str:
    """Create compact high-signal Markdown briefing for DeepSeek Harness semantic review."""
    lines: List[str] = []
    lines.append(f"# LLM Semantic Review Digest — `{contract['case_id']}`\n")
    lines.append("## 1. Detected Case Contract")
    lines.append(f"- `case_id`: `{contract['case_id']}`")
    lines.append(f"- `output_contract_fields`: `{json.dumps(contract['output_contract_fields'], ensure_ascii=False)}`")
    lines.append(f"- `required_output_files`: `{json.dumps(contract['required_output_files'], ensure_ascii=False)}`")
    lines.append(f"- Managed files discovered: **{len(records)}** | Disposition counts: `{json.dumps(mat['counts'], ensure_ascii=False)}`\n")

    lines.append("## 2. Administrative Version Notes & Companion Manifests (READ CAREFULLY)")
    note_recs = [
        r for r in records
        if r["readable"] and metadata_map[r["file_id"]]["fields"]["doc_type"]["value"] in ("admin_notes_and_manifests", "metadata_and_tables")
    ]
    if not note_recs:
        lines.append("- None auto-classified; inspect file list below if any file contains version instructions.\n")
    else:
        for nr in note_recs:
            lines.append(f"### `{nr['rel_path']}` (`{nr['file_id']}`, {nr['sniff']['detected_kind']})")
            lines.append("```text")
            lines.append((texts.get(nr["file_id"], "") or "").strip()[:3000])
            lines.append("```\n")

    lines.append("## 3. Multi-File Version Families & Conflicts")
    multi_fams = [f for f in lineage["families"] if f["member_count"] > 1 or f["fork_conflict"]]
    if not multi_fams:
        lines.append("- No multi-file families detected automatically; check whether renamed aliases exist in the file list.\n")
    else:
        for fam in multi_fams:
            lines.append(f"- **{fam['family_id']}** (canonical: `{fam['canonical_path']}`, fork_conflict={fam['fork_conflict']}):")
            for m in fam["members"]:
                lines.append(f"  - `{m['file_id']}` `{m['rel_path']}` -> `{m['version_status']}` (superseded_by={m['superseded_by']}, sha={m['sha256_prefix']})")
            for e in fam["edges"]:
                diff_s = ""
                if e.get("diff_summary"):
                    ds = e["diff_summary"]
                    diff_s = f" | sim={ds['line_similarity']}, delta_lines={ds['delta_lines']}"
                lines.append(f"  - edge: `{e['from_id']}` --{e['relation']}--> `{e['to_id']}` signals={e['signals']}{diff_s}")
        lines.append("")

    if lineage["warnings"]:
        lines.append("## 4. Version/Filename Warnings")
        for w in lineage["warnings"]:
            lines.append(f"- `{w['warning_code']}` ({w['family_id']}): {w['detail']} (canonical=`{w['canonical_file']}`, misleading=`{w['misleading_file']}`)")
        lines.append("")

    lines.append("## 5. Exceptions & Unreadable/Corrupt Items")
    if not exceptions:
        lines.append("- None.\n")
    else:
        for ex in exceptions:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} | Recovery: {ex['recovery_action']}")
        lines.append("")

    lines.append("## 6. File Inventory & Content Previews (for Semantic Verification)")
    for r in records:
        fid = r["file_id"]
        mf = metadata_map[fid]["fields"]
        vinfo = lineage["file_version_info"][fid]
        preview = re.sub(r"\s+", " ", (texts.get(fid, "") or "")[:360]).strip()
        lines.append(
            f"- `{fid}` `{r['rel_path']}` | kind=`{r['sniff']['detected_kind']}` | perm=`{r['permissions_octal']}` | "
            f"status=`{vinfo['version_status']}` | title=`{mf['title']['value']}` | authors=`{mf['authors']['value']}` | "
            f"year=`{mf['year']['value']}` | ver=`{mf['internal_version']['value']}` | preview: `{preview[:220]}`"
        )

    if contract.get("questions"):
        lines.append("## 6b. Workorder Searches / Questions Detected in case.json")
        for q in contract["questions"]:
            lines.append(f"- `{q['question_id']}`: {q['question']}")
        lines.append("")

    lines.append("\n## 7. Optional Semantic Override Schema (`/app/work/llm_overrides.json`)")
    lines.append("If you spot nuanced admin version notes, cross-file aliases, metadata corrections grounded in file content, or case-specific `output_contract` fields, write `/app/work/llm_overrides.json` with any subset of:")
    lines.append("""```json
{
  "metadata_overrides": {
    "F0001": {
      "title": {"value": "...", "source_file": "...", "source_locator": "page:1", "method": "llm_verified_from_source"}
    }
  },
  "version_overrides": [
    {"newer_file_id": "F0003", "older_file_id": "F0001", "relation": "supersedes", "reason": "Admin note line 4 explicitly deprecates F0001"}
  ],
  "contract_field_overrides": {},
  "additional_findings": [],
  "uncertainty_notes": []
}
```""")
    return "\n".join(lines) + "\n"


def run_stage1(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path, expand_archives: bool = True) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    op_log = output_dir / "operation_log.jsonl"
    if op_log.exists():
        op_log.unlink()

    tools = detect_available_tools()
    contract = parse_case_and_contract(input_dir)
    append_jsonl(op_log, {"event": "stage1_start", "case_id": contract["case_id"], "input_dir": str(input_dir), "tools": tools})

    inv = inventory_input_tree(input_dir, work_dir, op_log, expand_archives=expand_archives)
    records = inv["records"]
    exceptions = list(inv["exceptions"])

    if not records:
        exceptions.append({
            "error_code": "ERR_EMPTY_INPUT_CORPUS",
            "file_id": None,
            "path": ".",
            "severity": "error",
            "reason": "Input directory contains zero discoverable library files.",
            "recovery_action": "Verify input mount path and directory permissions before re-running.",
            "recorded_at": utc_now_iso(),
        })

    # Extract contents for all readable non-corrupt files
    extractions: Dict[str, Dict[str, Any]] = {}
    texts: Dict[str, str] = {}
    for r in records:
        fid = r["file_id"]
        if not r["readable"]:
            extractions[fid] = {"text": "", "pages": [], "embedded_meta": {}, "method": "unreadable", "warnings": [], "error": "unreadable"}
            texts[fid] = ""
            continue
        ext = extract_document_content(pathlib.Path(r["abs_path"]), r["sniff"])
        extractions[fid] = ext
        texts[fid] = ext.get("text") or ""
        if ext.get("error"):
            exceptions.append({
                "error_code": "ERR_EXTRACTION_FAILED",
                "file_id": fid,
                "path": r["rel_path"],
                "severity": "warning",
                "reason": str(ext["error"]),
                "recovery_action": "Inspect file encryption, encoding, or corruption; file preserved as-is.",
                "recorded_at": utc_now_iso(),
            })
        for w in ext.get("warnings") or []:
            if w.startswith("scanned_or_low_text_pages:"):
                exceptions.append({
                    "error_code": "ERR_SCANNED_NO_TEXT",
                    "file_id": fid,
                    "path": r["rel_path"],
                    "severity": "warning",
                    "reason": f"PDF contains low/empty text layer ({w}); OCR unavailable or produced no text.",
                    "recovery_action": "Run OCR (e.g. tesseract with matching language pack) on listed pages.",
                    "recorded_at": utc_now_iso(),
                })

    # Metadata extraction with companion cross-check
    companion_index = _extract_companion_metadata(records, texts)
    metadata_map: Dict[str, Dict[str, Any]] = {}
    metadata_conflicts: List[Dict[str, Any]] = []
    for r in records:
        fid = r["file_id"]
        mres = _extract_provenance_metadata(r, extractions[fid], companion_index)
        metadata_map[fid] = mres
        for c in mres["conflicts"]:
            metadata_conflicts.append({"file_id": fid, "rel_path": r["rel_path"], **c})

    # Dual-layer dedup & 4-signal version lineage DAG
    lineage = build_dedup_and_version_lineage(records, texts, metadata_map, op_log)

    # Non-destructive materialization + SHA-256 verification
    mat = materialize_library(records, metadata_map, lineage, output_dir, op_log)
    exceptions.extend(mat["copy_exceptions"])

    # Combine manifest rows
    placement_by_id = {p["file_id"]: p for p in mat["placements"]}
    manifest_items: List[Dict[str, Any]] = []
    csv_rows: List[Dict[str, Any]] = []
    for r in records:
        fid = r["file_id"]
        p = placement_by_id[fid]
        vinfo = lineage["file_version_info"][fid]
        mf = metadata_map[fid]["fields"]
        manifest_items.append({
            "file_id": fid,
            "source_rel_path": r["rel_path"],
            "target_rel_path": p["target_rel_path"],
            "origin_archive": r["origin_archive"],
            "disposition": p["disposition"],
            "readable": r["readable"],
            "permissions_octal": r["permissions_octal"],
            "is_symlink": r["is_symlink"],
            "symlink_target": r["symlink_target"],
            "size_bytes": r["size_bytes"],
            "mtime_iso": r["mtime_iso"],
            "source_sha256": r["sha256"],
            "target_sha256": p["target_sha256"],
            "hash_verified": p["hash_verified"],
            "sniff": r["sniff"],
            "extraction_method": extractions[fid].get("method"),
            "extraction_warnings": extractions[fid].get("warnings"),
            "family_id": vinfo["family_id"],
            "version_status": vinfo["version_status"],
            "canonical_file_id": vinfo["canonical_file_id"],
            "superseded_by": vinfo["superseded_by"],
            "metadata": mf,
        })
        csv_rows.append({
            "file_id": fid,
            "source_rel_path": r["rel_path"],
            "target_rel_path": p["target_rel_path"] or "",
            "disposition": p["disposition"],
            "detected_kind": r["sniff"]["detected_kind"],
            "size_bytes": r["size_bytes"],
            "permissions_octal": r["permissions_octal"],
            "sha256": r["sha256"] or "",
            "family_id": vinfo["family_id"],
            "version_status": vinfo["version_status"],
            "superseded_by": vinfo["superseded_by"] or "",
            "doc_type": mf["doc_type"]["value"] or "",
            "title": mf["title"]["value"] or "",
            "title_source": f"{mf['title']['source_file']}@{mf['title']['source_locator']}" if mf["title"]["source_file"] else "",
            "authors": mf["authors"]["value"] or "",
            "authors_source": f"{mf['authors']['source_file']}@{mf['authors']['source_locator']}" if mf["authors"]["source_file"] else "",
            "year": mf["year"]["value"] or "",
            "document_date": mf["document_date"]["value"] or "",
            "doi": mf["doi"]["value"] or "",
            "project_id": mf["project_id"]["value"] or "",
            "internal_version": mf["internal_version"]["value"] or "",
            "access_scope": mf["access_scope"]["value"] or "",
            "retention_policy": mf["retention_policy"]["value"] or "",
        })

    # Write core output artifacts
    manifest_obj = {
        "schema_version": "research-library-steward/v1",
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "control_files_excluded": inv["control_files"],
        "empty_directories": inv["empty_dirs"],
        "tools_detected": tools,
        "accounting": {
            "total_discovered": len(records),
            "ingested": mat["counts"].get("ingested", 0),
            "deduplicated_alias": mat["counts"].get("deduplicated_alias", 0),
            "quarantined": mat["counts"].get("quarantined", 0),
            "skipped_with_reason": mat["counts"].get("skipped_with_reason", 0),
            "conservation_holds": (
                mat["counts"].get("ingested", 0)
                + mat["counts"].get("deduplicated_alias", 0)
                + mat["counts"].get("quarantined", 0)
                + mat["counts"].get("skipped_with_reason", 0)
                == len(records)
            ),
        },
        "files": manifest_items,
    }
    write_json(output_dir / "manifest.json", manifest_obj)
    write_json(output_dir / "metadata_catalog.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "total_files": len(manifest_items),
        "metadata_conflicts": metadata_conflicts,
        "records": [{"file_id": m["file_id"], "source_rel_path": m["source_rel_path"], "metadata": m["metadata"]} for m in manifest_items],
    })
    write_metadata_catalog_csv(output_dir / "metadata_catalog.csv", csv_rows)
    write_json(output_dir / "version_lineage.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "families": lineage["families"],
        "exact_duplicate_groups": lineage["exact_duplicate_groups"],
        "content_equivalent_groups": lineage["content_equivalent_groups"],
        "admin_directives": lineage["admin_directives"],
        "warnings": lineage["warnings"],
    })
    write_json(output_dir / "exceptions_and_recovery.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "total_exceptions": len(exceptions),
        "exceptions": exceptions,
        "metadata_conflicts": metadata_conflicts,
        "version_warnings": lineage["warnings"],
    })

    # Archive handover card
    handover_card = {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "archive_root": "library/",
        "preservation_summary": {
            "total_discovered": len(records),
            "canonical_current_count": sum(1 for m in manifest_items if m["version_status"] == "canonical_current"),
            "superseded_or_draft_preserved": sum(1 for m in manifest_items if m["version_status"] in ("superseded", "draft_or_preprint", "content_equivalent_alias")),
            "exact_duplicates_aliased": mat["counts"].get("deduplicated_alias", 0),
            "quarantined_count": mat["counts"].get("quarantined", 0),
            "skipped_with_reason_count": mat["counts"].get("skipped_with_reason", 0),
            "sha256_verified_files": mat["sha256_count"],
        },
        "retention_policy": contract["rules"].get("retention_policy") or "Preserved raw+canonical+superseded tiers; specify institutional retention window before purge.",
        "access_and_permissions": {
            "policy_from_case": contract["rules"].get("permissions_policy"),
            "unreadable_items": [m["source_rel_path"] for m in manifest_items if not m["readable"]],
            "restricted_mode_items": [m["source_rel_path"] for m in manifest_items if m["permissions_octal"] in ("0o0", "0o400", "0o600")],
        },
        "replay_command": "python3 replay_verify.py --output-dir .",
    }
    write_json(output_dir / "archive_handover_card.json", handover_card)

    # Copy standalone replay_verify.py into output_dir for third-party verification
    replay_src = SCRIPT_DIR / "replay_verify.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_verify.py")

    # Save work state for Stage-3 finalization
    work_state = {
        "case_id": contract["case_id"],
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "contract": contract,
        "tools": tools,
    }
    write_json(work_dir / "steward_state.json", work_state)

    # Write concise LLM review digest
    digest_md = build_llm_review_digest(contract, records, texts, metadata_map, lineage, exceptions, mat)
    (work_dir / "llm_review_digest.md").write_text(digest_md, encoding="utf-8")

    # Write early honest result.json (Stage 1 checkpoint — always valid!)
    has_blocking = any(ex["severity"] in ("error", "critical") for ex in exceptions) or any(f["fork_conflict"] for f in lineage["families"])
    early_status = "partial" if has_blocking else "completed"
    early_result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": early_status,
        "stage": "stage1_deterministic_complete",
        "generated_at": utc_now_iso(),
        "summary": {
            "total_discovered": len(records),
            "accounting": manifest_obj["accounting"],
            "families_count": len(lineage["families"]),
            "exact_duplicate_groups": len(lineage["exact_duplicate_groups"]),
            "content_equivalent_groups": len(lineage["content_equivalent_groups"]),
            "exceptions_count": len(exceptions),
            "metadata_conflicts_count": len(metadata_conflicts),
            "fork_conflicts_count": sum(1 for f in lineage["families"] if f["fork_conflict"]),
        },
        "artifacts": {
            "library_root": "library/",
            "directory_tree": "directory_tree.txt",
            "manifest": "manifest.json",
            "metadata_catalog_json": "metadata_catalog.json",
            "metadata_catalog_csv": "metadata_catalog.csv",
            "version_lineage": "version_lineage.json",
            "sha256sums": "SHA256SUMS.txt",
            "exceptions_and_recovery": "exceptions_and_recovery.json",
            "archive_handover_card": "archive_handover_card.json",
            "operation_log": "operation_log.jsonl",
            "replay_verifier": "replay_verify.py",
        },
        "sources": [m["source_rel_path"] for m in manifest_items],
        "uncertainty": [
            {"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]}
            for ex in exceptions
            if ex["severity"] in ("warning", "error", "critical")
        ],
        "change_records": [
            {"file_id": p["file_id"], "source": p["source_rel_path"], "target": p["target_rel_path"], "disposition": p["disposition"], "hash_verified": p["hash_verified"]}
            for p in mat["placements"]
        ],
    }

    # Ensure every dynamically requested output_contract field exists in early result.json
    for field in contract["output_contract_fields"]:
        if field not in early_result:
            early_result[field] = _map_contract_field(field, manifest_obj, lineage, exceptions, handover_card)

    write_json(output_dir / "result.json", early_result)
    append_jsonl(op_log, {"event": "stage1_complete", "status": early_status, "total_discovered": len(records), "exceptions": len(exceptions)})
    return early_result


def _map_contract_field(
    field: str,
    manifest_obj: Dict[str, Any],
    lineage: Dict[str, Any],
    exceptions: List[Dict[str, Any]],
    handover_card: Dict[str, Any],
) -> Any:
    """Heuristically bind dynamic case.json output_contract keys to real computed structures."""
    low = field.lower()
    if any(k in low for k in ("manifest", "inventory", "file_list", "files", "catalog")):
        return manifest_obj["files"]
    if any(k in low for k in ("version", "lineage", "family", "families", "dedup", "duplicate")):
        return {
            "families": lineage["families"],
            "exact_duplicate_groups": lineage["exact_duplicate_groups"],
            "content_equivalent_groups": lineage["content_equivalent_groups"],
        }
    if any(k in low for k in ("exception", "error", "skip", "failure", "recovery", "conflict")):
        return exceptions
    if any(k in low for k in ("archive", "handover", "retention", "permission")):
        return handover_card
    if any(k in low for k in ("tree", "directory", "structure")):
        return "directory_tree.txt"
    if any(k in low for k in ("hash", "checksum", "sha256", "integrity")):
        return "SHA256SUMS.txt"
    if any(k in low for k in ("log", "audit", "operation")):
        return "operation_log.jsonl"
    return {"artifact_ref": "manifest.json", "note": "Populated in Stage 1; refine via llm_overrides.json if task requires custom structure."}


def main() -> int:
    ap = argparse.ArgumentParser(description="Research Library Steward — Stage 1 deterministic ingestion & analysis")
    ap.add_argument("--input", required=True, help="Input directory containing case.json, task.md, and library files")
    ap.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    ap.add_argument("--output", required=True, help="Output directory (e.g. /app/output)")
    ap.add_argument("--no-expand-archives", action="store_true", help="Inspect archives without expanding them")
    args = ap.parse_args()

    res = run_stage1(
        pathlib.Path(args.input),
        pathlib.Path(args.work),
        pathlib.Path(args.output),
        expand_archives=not args.no_expand_archives,
    )
    print(json.dumps({
        "case_id": res["case_id"],
        "status": res["status"],
        "summary": res["summary"],
        "review_digest": str(pathlib.Path(args.work) / "llm_review_digest.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
