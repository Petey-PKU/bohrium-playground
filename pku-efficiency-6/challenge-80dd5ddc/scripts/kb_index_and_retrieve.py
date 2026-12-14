#!/usr/bin/env python3
"""Stage-1 library audit, evidence_id coordinate indexer & 5-pool retriever for challenge-80dd5ddc v2.0.

Key v2.0 upgrades:
- Assigns every indexed unit a globally unique stable `evidence_id` (E0001...)
- Clean deduplicated BM25 (exact duplicates excluded from IDF skew, aliases forwarded!)
- Multi-format admin/alias table parser (MD, TXT, CSV/TSV, JSON, XLSX) + partial-order version DAG
- 5 separate evidence pools (current / historical / conflicting / administrative / blocked)
- Bilingual EN<->ZH query bridge + exact phrase + per-document diversity cap
- Complete Document Identity & Outline Map + unabridged top chunks + `--read-doc` & `--query`
- Incremental atomic Checkpoints 0/1/2 + symlink confinement + 4-tuple permissions + 120s OCR cap
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import pathlib
import re
import shutil
import stat
import sys
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from kb_common import (  # noqa: E402
    ADMIN_DIRECTIVE_RE,
    ADMIN_STRONG_NAME_RE,
    DATE_ISO_RE,
    DOI_RE,
    OCRBudget,
    VERSION_TOKEN_RE,
    append_jsonl,
    detect_available_tools,
    extract_coordinate_chunks,
    extract_technical_signals,
    normalize_for_identity,
    parse_qa_case_and_questions,
    sha256_file,
    sha256_text,
    sniff_file_type,
    tokenize_search,
    utc_now_iso,
    write_json_atomic,
    write_text_atomic,
)

CONTROL_FILENAMES = {"case.json", "task.md", "questions.json", "queries.json", "qa_questions.json"}
CONTROL_DIRS = {"environment", "__pycache__", ".git"}


def _load_retrieval_config() -> Dict[str, Any]:
    cfg_path = SCRIPT_DIR.parent / "templates" / "retrieval_config.json"
    if cfg_path.is_file():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _is_within(child: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _normalize_stem(filename: str) -> str:
    stem = pathlib.PurePosixPath(filename).stem.lower()
    stem = re.sub(r"[\s_\-.]*(?:v|ver|version|rev|revision|r)[ \t]*\d+(?:\.\d+)*", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:final|draft|copy|backup|bak|old|new|latest|revised|updated|obsolete|deprecated|副本|备份|旧版|新版|定稿|草稿|修订)", "", stem)
    stem = re.sub(r"[\s_\-.]*\(\d+\)$", "", stem)
    stem = re.sub(r"[\s_\-.]*(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}", "", stem)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", stem).strip("_") or "unnamed"


def _parse_ver_tuple(val: Optional[str]) -> Optional[Tuple[int, ...]]:
    if not val:
        return None
    m = VERSION_TOKEN_RE.search(val)
    s = (m.group(1) or m.group(2)) if m else None
    if not s:
        m2 = re.search(r"(\d+(?:\.\d+)*)", val)
        s = m2.group(1) if m2 else None
    if not s:
        return None
    try:
        return tuple(int(p) for p in s.split("."))
    except Exception:
        return None


def _resolve_ref(token: str, rel_map: Dict[str, str], bn_multi: Dict[str, List[str]]) -> Tuple[Optional[str], Optional[List[str]]]:
    t = token.strip().strip("`\"'()[]<>.,;:").lower()
    if not t:
        return None, None
    if t in rel_map:
        return rel_map[t], None
    bn = pathlib.PurePosixPath(t).name
    if bn in bn_multi:
        c = bn_multi[bn]
        return (c[0], None) if len(c) == 1 else (None, c)
    return None, None


# ---------------------------------------------------------------------------
# Phase 1: Corpus Audit, Coordinate Extraction & Partial-Order Identity Graph
# ---------------------------------------------------------------------------

def audit_and_index_corpus(input_dir: pathlib.Path, op_log: pathlib.Path) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    empty_dirs: List[str] = []
    visited_real: Set[str] = set()
    fcount = 0
    root_res = input_dir.resolve()

    def add_exc(code: str, path_str: str, reason: str, severity: str = "warning", recovery: str = "", file_id: Optional[str] = None) -> None:
        item = {"error_code": code, "file_id": file_id, "path": path_str, "severity": severity, "reason": reason, "recovery_action": recovery, "recorded_at": utc_now_iso()}
        exceptions.append(item)
        append_jsonl(op_log, {"event": "exception", **item})

    def walk(cur: pathlib.Path, rel_prefix: str = "") -> None:
        nonlocal fcount
        try:
            real = str(cur.resolve())
        except Exception:
            real = str(cur)
        if real in visited_real:
            add_exc("ERR_CYCLIC_SYMLINK", rel_prefix or ".", f"Cyclic symlink to {real}", "error", "Remove cyclic symlink.")
            return
        visited_real.add(real)
        try:
            dm = stat.S_IMODE(os.lstat(cur).st_mode)
            if rel_prefix and (dm & 0o555) == 0:
                add_exc("ERR_PERMISSION_DENIED", rel_prefix, f"Directory has POSIX mode {oct(dm)} (no read/exec bits).", "error", f"Grant chmod u+rx on '{rel_prefix}'.")
                return
        except OSError:
            pass
        try:
            entries = sorted(os.listdir(cur))
        except PermissionError as exc:
            add_exc("ERR_PERMISSION_DENIED", rel_prefix or ".", f"Directory unreadable: {exc}", "error", f"Grant read+execute permission on '{rel_prefix or '.'}'.")
            return
        except OSError as exc:
            add_exc("ERR_IO_READ", rel_prefix or ".", str(exc), "error", "Check filesystem permissions.")
            return

        if not entries and rel_prefix:
            empty_dirs.append(rel_prefix)
            add_exc("ERR_EMPTY_DIR", rel_prefix, "Empty directory contains no files.", "info", "Verify whether expected materials are missing.")
            return

        for name in entries:
            if name in (".DS_Store", "Thumbs.db"):
                continue
            full = cur / name
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            if not rel_prefix and (name in CONTROL_FILENAMES or (name in CONTROL_DIRS and full.is_dir())):
                continue
            try:
                lst = os.lstat(full)
            except OSError as exc:
                add_exc("ERR_LSTAT_FAILED", rel, str(exc), "error", "Verify permissions.")
                continue
            mode_int = stat.S_IMODE(lst.st_mode)
            mode_oct = oct(mode_int)
            is_link = stat.S_ISLNK(lst.st_mode)
            target = os.readlink(full) if is_link else None

            if is_link:
                if not full.exists():
                    fcount += 1
                    fid = f"D{fcount:04d}"
                    records.append({"file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name, "is_symlink": True, "symlink_target": target, "posix_mode": mode_oct, "permissions_octal": mode_oct, "readable": False, "authorized_for_processing": False, "size_bytes": 0, "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"), "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "broken_symlink", "is_corrupt": True, "is_empty": False, "extension_mismatch": False}, "extraction_status": "broken_symlink"})
                    add_exc("ERR_BROKEN_SYMLINK", rel, f"Target missing: {target}", "error", f"Restore '{target}'.", fid)
                    continue
                if not _is_within(full, root_res):
                    fcount += 1
                    fid = f"D{fcount:04d}"
                    records.append({"file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name, "is_symlink": True, "symlink_target": target, "posix_mode": mode_oct, "permissions_octal": mode_oct, "readable": False, "authorized_for_processing": False, "size_bytes": 0, "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"), "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "out_of_scope_symlink", "is_corrupt": False, "is_empty": False, "extension_mismatch": False}, "extraction_status": "symlink_outside_scope"})
                    add_exc("ERR_SYMLINK_OUTSIDE_SCOPE", rel, f"Symlink target '{target}' escapes /input root; not followed.", "error", "Copy authorized file inside /input.", fid)
                    continue
                if full.is_dir():
                    walk(full, rel)
                    continue

            if full.is_dir():
                walk(full, rel)
                continue
            if not full.is_file():
                continue

            fcount += 1
            fid = f"D{fcount:04d}"
            st = full.stat()
            eff_mode = stat.S_IMODE(st.st_mode)
            eff_oct = oct(eff_mode)
            mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")

            if (eff_mode & 0o444) == 0:
                records.append({"file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name, "is_symlink": is_link, "symlink_target": target, "posix_mode": eff_oct, "permissions_octal": eff_oct, "readable": False, "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False, "size_bytes": st.st_size, "mtime_iso": mtime_iso, "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "is_corrupt": False, "is_empty": False, "extension_mismatch": False}, "extraction_status": "permission_denied"})
                add_exc("ERR_PERMISSION_DENIED", rel, f"File has POSIX mode {eff_oct} with zero read bits.", "error", f"Grant chmod u+r on '{rel}'.", fid)
                continue

            digest, herr = sha256_file(full)
            if herr is not None:
                records.append({"file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name, "is_symlink": is_link, "symlink_target": target, "posix_mode": eff_oct, "permissions_octal": eff_oct, "readable": False, "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False, "size_bytes": st.st_size, "mtime_iso": mtime_iso, "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "is_corrupt": False, "is_empty": False, "extension_mismatch": False}, "extraction_status": "permission_denied"})
                add_exc("ERR_PERMISSION_DENIED" if "PermissionError" in herr else "ERR_IO_READ", rel, herr, "error", f"Grant chmod u+r on '{rel}'.", fid)
                continue

            sniff = sniff_file_type(full)
            restricted_name = bool(re.search(r"(restricted|confidential|private_only|no_disclosure|绝密|保密)", rel, re.IGNORECASE))
            records.append({"file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name, "is_symlink": is_link, "symlink_target": target, "posix_mode": eff_oct, "permissions_octal": eff_oct, "readable": True, "effective_readability": True, "authorized_for_processing": True, "authorized_for_disclosure": not restricted_name, "size_bytes": st.st_size, "mtime_iso": mtime_iso, "sha256": digest, "sniff": sniff, "extraction_status": "pending"})
            if sniff.get("is_empty"):
                add_exc("ERR_EMPTY_FILE", rel, "Zero-byte file.", "warning", "Verify transfer integrity.", fid)
            if sniff.get("extension_mismatch"):
                add_exc("ERR_EXTENSION_MISMATCH", rel, f"Extension {sniff['extension']} mismatches detected kind {sniff['detected_kind']}.", "warning", "Verify format.", fid)
            if sniff.get("is_corrupt"):
                add_exc("ERR_CORRUPT_FILE", rel, str(sniff.get("corrupt_reason")), "error", "Provide intact file copy.", fid)

    walk(input_dir)
    if not records:
        add_exc("ERR_EMPTY_INPUT_CORPUS", ".", "Input directory contains zero discoverable files.", "error", "Verify input mount path and permissions.")

    # Extract chunks with (sha256, detected_kind, is_corrupt, is_empty) cache key (ZERO cross-format pollution!) & 120s OCR budget
    ocr_budget = OCRBudget(max_total_seconds=120.0, max_pages_per_file=6)
    sha_cache: Dict[Tuple[str, str, bool, bool], Dict[str, Any]] = {}
    all_chunks: List[Dict[str, Any]] = []
    texts: Dict[str, str] = {}
    xlsx_rows_by_fid: Dict[str, List[Dict[str, Any]]] = {}
    truncated_by_fid: Dict[str, bool] = {}
    approx_pdf_by_fid: Dict[str, bool] = {}
    doc_meta: Dict[str, Dict[str, Any]] = {}
    ev_counter = 0

    for r in records:
        fid = r["file_id"]
        if not r["readable"]:
            texts[fid] = ""
            xlsx_rows_by_fid[fid] = []
            truncated_by_fid[fid] = False
            approx_pdf_by_fid[fid] = False
            doc_meta[fid] = {"title": None, "internal_version": None, "document_date": None, "doi": None, "is_admin_note": False, "sections": []}
            r["metadata"] = doc_meta[fid]
            r["chunk_count"] = 0
            continue

        # Enforce authorized_for_disclosure isolation: never leak restricted raw text into public evidence_index / dossier / CSV!
        if not r.get("authorized_for_disclosure", True):
            texts[fid] = ""
            xlsx_rows_by_fid[fid] = []
            truncated_by_fid[fid] = False
            approx_pdf_by_fid[fid] = False
            r["extraction_method"] = "redacted_disclosure_policy"
            r["extraction_truncated"] = False
            r["approximate_pdf_fallback"] = False
            r["extraction_warnings"] = ["disclosure_restricted_redacted"]
            r["extraction_status"] = "disclosure_restricted"
            r["chunk_count"] = 0
            doc_meta[fid] = {
                "title": "[REDACTED: restricted disclosure policy]",
                "internal_version": None,
                "document_date": None,
                "doi": None,
                "is_admin_note": False,
                "sections": [],
                "page_count": None,
            }
            r["metadata"] = doc_meta[fid]
            add_exc(
                "ERR_DISCLOSURE_RESTRICTED",
                r["rel_path"],
                "File marked restricted/confidential (authorized_for_disclosure=false); raw text excluded from public index and outputs.",
                "warning",
                "Obtain disclosure authorization before citing or publishing file contents.",
                fid,
            )
            continue

        sha = r["sha256"]
        cache_key = (sha, r["sniff"]["detected_kind"], bool(r["sniff"].get("is_corrupt")), bool(r["sniff"].get("is_empty"))) if sha else None
        if cache_key and cache_key in sha_cache:
            base_ext = json.loads(json.dumps(sha_cache[cache_key]))
            for ch in base_ext.get("chunks") or []:
                ch["file_id"] = fid
                ch["rel_path"] = r["rel_path"]
                ch["chunk_id"] = re.sub(r"^D\d+:", f"{fid}:", ch["chunk_id"])
            ext = base_ext
        else:
            ext = extract_coordinate_chunks(pathlib.Path(r["abs_path"]), r["sniff"], fid, r["rel_path"], ocr_budget=ocr_budget)
            if cache_key:
                sha_cache[cache_key] = json.loads(json.dumps(ext))

        texts[fid] = ext.get("full_text") or ""
        xlsx_rows_by_fid[fid] = ext.get("xlsx_rows") or []
        truncated_by_fid[fid] = bool(ext.get("truncated"))
        approx_pdf_by_fid[fid] = bool(ext.get("approximate_pdf_fallback"))
        r["extraction_method"] = ext.get("method")
        r["extraction_truncated"] = truncated_by_fid[fid]
        r["approximate_pdf_fallback"] = approx_pdf_by_fid[fid]
        r["extraction_warnings"] = ext.get("warnings") or []
        fchunks = ext.get("chunks") or []
        r["chunk_count"] = len(fchunks)

        if ext.get("error"):
            if r["sniff"].get("pdf_eof_missing") and ext.get("error") == "truncated_pdf_missing_eof":
                r["sniff"]["is_corrupt"] = True
                r["sniff"]["corrupt_reason"] = "truncated_pdf_missing_eof"
                r["extraction_status"] = "failed"
                add_exc("ERR_CORRUPT_FILE", r["rel_path"], "truncated_pdf_missing_eof (unrecoverable)", "error", "Provide intact PDF copy.", fid)
            else:
                r["extraction_status"] = "failed"
                add_exc("ERR_EXTRACTION_FAILED", r["rel_path"], str(ext["error"]), "error", "Inspect encryption/corruption.", fid)
        elif any(w.startswith("scanned_or_low_text_pages:") for w in r["extraction_warnings"]):
            r["extraction_status"] = "partial_scanned_no_text" if fchunks else "scanned_no_text"
            add_exc("ERR_SCANNED_NO_TEXT", r["rel_path"], f"Low/no text layer ({r['extraction_warnings']}).", "warning", "Run OCR with matching language pack.", fid)
            if "ocr_global_budget_exhausted" in r["extraction_warnings"]:
                add_exc("ERR_OCR_BUDGET_EXCEEDED", r["rel_path"], "Global 120s OCR budget exhausted.", "warning", "Run offline OCR on remaining pages.", fid)
        elif any(w == "truncated_pdf_eof_recovered" for w in r["extraction_warnings"]):
            r["extraction_status"] = "indexed" if fchunks else "no_text"
            add_exc("WARN_PDF_EOF_RECOVERED", r["rel_path"], "PDF lacked trailing %%EOF marker but readable pages were recovered in read-only mode.", "warning", "Verify PDF completeness against original source if needed.", fid)
        else:
            r["extraction_status"] = "indexed" if fchunks else "no_text"

        if truncated_by_fid[fid]:
            add_exc("WARN_CONTENT_TRUNCATED", r["rel_path"], f"Content truncated during extraction ({r['extraction_warnings']}).", "warning", "Inspect remaining pages directly if required.", fid)

        txt = texts[fid]
        emb = ext.get("embedded_meta") or {}
        title = emb.get("title")
        if not title and txt.strip():
            m_kv = re.search(r"(?:^|\n)[ \t]*(?:Title|标题)[ \t]*[:：][ \t]*([^\n]{3,220})", txt[:2000], re.IGNORECASE)
            m_h1 = re.search(r"(?:^|\n)[ \t]*#[ \t]+([^\n]{3,220})", txt[:2000])
            if m_kv:
                title = m_kv.group(1).strip()
            elif m_h1:
                title = m_h1.group(1).strip()
            else:
                fl = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                if fl:
                    title = fl[0][:180]
        # Single-line version regex (never crosses newline!)
        m_ver = re.search(
            r"(?:^|\n)[ \t]*(?:Version|Rev(?:ision)?|版本|修订版)[ \t]*[:：]?[ \t]*([Vv]?\d+(?:\.\d+)*(?:[ \t]*[-–(][A-Za-z\u4e00-\u9fff0-9_]{1,20}\)?)?)(?=[ \t]*(?:\n|$))",
            txt[:3000],
            re.IGNORECASE,
        )
        header_region = re.split(r"\n#*\s*(?:References|Bibliography|参考文献)\b", txt[:4000], flags=re.IGNORECASE)[0][:2500]
        m_date = DATE_ISO_RE.search(header_region)
        m_doi = DOI_RE.search(header_region)
        kind = r["sniff"]["detected_kind"]
        dir_hits = len(ADMIN_DIRECTIVE_RE.findall(txt[:6000]))
        strong_name = bool(ADMIN_STRONG_NAME_RE.search(r["filename"]))
        is_admin = bool(
            (kind in ("markdown", "text", "json", "yaml") and (dir_hits >= 2 or (strong_name and dir_hits >= 1)))
            or (kind in ("csv", "tsv", "xlsx") and any(k in txt[:1500].lower() for k in ("alias", "superseded", "canonical", "obsolete", "replaced_by")))
        )
        sections = list(dict.fromkeys([c["section"] for c in fchunks if c.get("section")]))[:20]
        doc_meta[fid] = {
            "title": title,
            "internal_version": m_ver.group(1).strip() if m_ver else None,
            "document_date": m_date.group(1) if m_date else None,
            "doi": m_doi.group(1).rstrip(".,;)") if m_doi else None,
            "is_admin_note": is_admin,
            "sections": sections,
            "page_count": max([c["page"] for c in fchunks if c.get("page")], default=None),
        }
        r["metadata"] = doc_meta[fid]

        for ch in fchunks:
            ev_counter += 1
            ch["evidence_id"] = f"E{ev_counter:04d}"
            all_chunks.append(ch)

    # Build partial-order identity & version lineage (including CSV/TSV/JSON/XLSX alias tables!)
    lineage = _build_version_lineage(records, texts, xlsx_rows_by_fid, truncated_by_fid, doc_meta)
    for amb in lineage.get("ambiguities") or []:
        add_exc("ERR_AMBIGUOUS_BASENAME_REF", amb.get("source", ""), str(amb), "error", "Disambiguate basename reference using full relative path.")

    by_id = {r["file_id"]: r for r in records}
    for r in records:
        vi = lineage["file_version_info"][r["file_id"]]
        r["document_id"] = vi["document_id"]
        r["family_id"] = vi["document_id"]
        r["version_status"] = vi["version_status"]
        r["canonical_file_id"] = vi["canonical_file_id"]
        r["superseded_by"] = vi["superseded_by"]
        r["version_label"] = doc_meta[r["file_id"]].get("internal_version") or _infer_version_label(r["filename"], vi["version_status"])

    for ch in all_chunks:
        r = by_id[ch["file_id"]]
        ch["sha256_prefix"] = (r["sha256"] or "")[:12]
        ch["document_id"] = r["document_id"]
        ch["family_id"] = r["document_id"]
        ch["version_status"] = r["version_status"]
        ch["version_label"] = r["version_label"]
        ch["superseded_by"] = r["superseded_by"]
        ch["is_admin_note"] = r["metadata"]["is_admin_note"]

    return {"records": records, "chunks": all_chunks, "texts": texts, "lineage": lineage, "exceptions": exceptions, "empty_dirs": empty_dirs, "ocr_budget": {"spent_s": round(ocr_budget.spent_seconds, 2), "pages": ocr_budget.pages_processed}}


def _infer_version_label(filename: str, vstatus: str) -> str:
    m = VERSION_TOKEN_RE.search(filename)
    return f"v{m.group(1) or m.group(2)}" if m else vstatus


def _build_version_lineage(
    records: List[Dict[str, Any]],
    texts: Dict[str, str],
    xlsx_rows_by_fid: Dict[str, List[Dict[str, Any]]],
    truncated_by_fid: Dict[str, bool],
    doc_meta: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    by_id = {r["file_id"]: r for r in records}
    rel_map = {r["rel_path"].lower(): r["file_id"] for r in records}
    bn_multi: Dict[str, List[str]] = defaultdict(list)
    for r in sorted(records, key=lambda x: x["rel_path"]):
        bn_multi[r["filename"].lower()].append(r["file_id"])
    name_cands = sorted(set(list(rel_map.keys()) + list(bn_multi.keys())), key=len, reverse=True)

    directives: List[Dict[str, Any]] = []
    ambiguities: List[Dict[str, Any]] = []

    for r in sorted(records, key=lambda x: x["rel_path"]):
        fid = r["file_id"]
        if not r["readable"] or r["sniff"].get("is_corrupt"):
            continue
        kind = r["sniff"]["detected_kind"]
        txt = texts.get(fid, "")

        # 1. Structured alias/version rows from CSV/TSV/XLSX/JSON
        _neg_re = re.compile(
            r"(?:\b(?:does\s+not|do\s+not|did\s+not|not|never|neither|no\s+longer)\s+(?:supersede|replace|override|alias)|并不(?:替代|取代)|未(?:替代|取代)|不(?:替代|取代)|并非别名)",
            re.IGNORECASE,
        )

        def _consume_srows(srows_in: List[Tuple[str, Dict[str, Any]]]) -> None:
            for loc, row in srows_in:
                file_self = str(row.get("filename") or row.get("file") or row.get("rel_path") or row.get("path") or "").strip()
                sup_target = str(row.get("supersedes") or row.get("replaces") or "").strip()
                newer_ref = str(row.get("canonical_file") or row.get("new_file") or row.get("superseding_file") or row.get("replaced_by") or row.get("superseded_by") or row.get("current_file") or "").strip()
                older_ref = str(row.get("old_file") or row.get("superseded_file") or "").strip()
                if file_self and sup_target and not newer_ref:
                    newer_ref = file_self
                    older_ref = sup_target
                elif not older_ref and file_self and file_self.lower() != newer_ref.lower():
                    older_ref = file_self

                raw_al = row.get("aliases") if isinstance(row.get("aliases"), list) else None
                al_str = str(row.get("alias") or row.get("alias_name") or row.get("old_name") or ("" if raw_al is not None else (row.get("aliases") or ""))).strip()
                al_list: List[str] = []
                if raw_al is not None:
                    al_list.extend(str(x).strip() for x in raw_al if str(x).strip())
                if al_str:
                    al_list.extend(p.strip() for p in re.split(r"[;,|]", al_str) if p.strip())

                status_val = str(row.get("status") or row.get("version_status") or "").strip().lower()
                if newer_ref and older_ref and newer_ref.lower() != older_ref.lower():
                    nf, na = _resolve_ref(newer_ref, rel_map, bn_multi)
                    of, oa = _resolve_ref(older_ref, rel_map, bn_multi)
                    if na or oa:
                        ambiguities.append({"source": f"{r['rel_path']}@{loc}", "refs": [newer_ref, older_ref]})
                    elif nf and of and nf != of:
                        directives.append({"source_file": r["rel_path"], "source_locator": loc, "relation": "administratively_supersedes", "ordered_pair": [nf, of], "alias_label": None})
                alias_tgt = newer_ref or older_ref or file_self
                if al_list and alias_tgt:
                    tf, ta = _resolve_ref(alias_tgt, rel_map, bn_multi)
                    if not ta and tf:
                        for al_item in al_list:
                            if al_item.lower() == alias_tgt.lower():
                                continue
                            af, _ = _resolve_ref(al_item, rel_map, bn_multi)
                            directives.append({"source_file": r["rel_path"], "source_locator": loc, "relation": "alias_of", "ordered_pair": [tf, af] if (af and af != tf) else [tf, tf], "alias_label": al_item})
                st_tgt = file_self or older_ref or newer_ref
                if st_tgt and status_val in ("obsolete", "deprecated", "retracted", "作废", "废弃", "淘汰"):
                    of, oa = _resolve_ref(st_tgt, rel_map, bn_multi)
                    if not oa and of:
                        directives.append({"source_file": r["rel_path"], "source_locator": loc, "relation": "mark_obsolete", "ordered_pair": [of, of], "alias_label": None})
                elif st_tgt and status_val in ("canonical", "canonical_current", "active", "current", "authoritative", "现行", "权威"):
                    cf, ca = _resolve_ref(st_tgt, rel_map, bn_multi)
                    if not ca and cf:
                        directives.append({"source_file": r["rel_path"], "source_locator": loc, "relation": "mark_canonical", "ordered_pair": [cf, cf], "alias_label": None})

        srows: List[Tuple[str, Dict[str, Any]]] = []
        parsed_json_ok = False
        if kind in ("csv", "tsv") and txt.strip():
            delim = "\t" if kind == "tsv" else ","
            try:
                for ridx, row in enumerate(csv.DictReader(io.StringIO(txt), delimiter=delim), 2):
                    if isinstance(row, dict):
                        srows.append((f"row:{ridx}", {str(k).strip().lower(): (str(v).strip() if v else "") for k, v in row.items() if k}))
            except Exception:
                pass
        elif kind == "xlsx":
            for xr in xlsx_rows_by_fid.get(fid) or []:
                srows.append((f"sheet:{xr['sheet']}, row:{xr['row']}", xr["fields"]))
        elif kind == "json" and txt.strip():
            try:
                obj = json.loads(txt)
                parsed_json_ok = True
                if isinstance(obj, list):
                    for i, it in enumerate(obj):
                        if isinstance(it, dict):
                            srows.append((f"$[{i}]", {str(k).strip().lower(): v for k, v in it.items()}))
                elif isinstance(obj, dict):
                    for lk in ("aliases", "version_notes", "directives", "supersessions", "documents", "records", "files"):
                        if isinstance(obj.get(lk), list):
                            for i, it in enumerate(obj[lk]):
                                if isinstance(it, dict):
                                    srows.append((f"$.{lk}[{i}]", {str(k).strip().lower(): v for k, v in it.items()}))
            except Exception:
                pass

        if srows:
            _consume_srows(srows)
        if parsed_json_ok:
            continue

        # 2. Markdown tables & Text prose
        if not doc_meta[fid]["is_admin_note"] or kind not in ("markdown", "text"):
            continue
        md_lines = txt.splitlines()
        md_tbl_lines: Set[int] = set()
        mi = 0
        while mi + 2 < len(md_lines):
            h_ln, sep_ln = md_lines[mi].strip(), md_lines[mi + 1].strip()
            if "|" in h_ln and "|" in sep_ln and re.match(r"^\|?\s*[:\-]{2,}[\s|:\-]*$", sep_ln):
                hdrs = [c.strip().lower().strip("`*") for c in h_ln.strip("|").split("|")]
                mj = mi + 2
                tbl_rows: List[Tuple[str, Dict[str, Any]]] = []
                while mj < len(md_lines) and "|" in md_lines[mj] and md_lines[mj].strip():
                    cells = [c.strip().strip("`") for c in md_lines[mj].strip().strip("|").split("|")]
                    rd = {hdrs[k]: (cells[k] if k < len(cells) else "") for k in range(len(hdrs)) if hdrs[k]}
                    if rd:
                        tbl_rows.append((f"md_table:L{mj + 1}", rd))
                        md_tbl_lines.add(mj + 1)
                    mj += 1
                if tbl_rows:
                    _consume_srows(tbl_rows)
                mi = mj
            else:
                mi += 1

        for lno, ln in enumerate(md_lines, 1):
            if lno in md_tbl_lines:
                continue
            s = ln.strip()
            if not s or (not ADMIN_DIRECTIVE_RE.search(s) and "|" not in s) or _neg_re.search(s):
                continue
            low = s.lower()
            mentions: List[Tuple[int, str, Optional[str], Optional[List[str]]]] = []
            spans: List[Tuple[int, int]] = []
            for c in name_cands:
                if len(c) < 4:
                    continue
                pos = low.find(c)
                if pos != -1:
                    sp = (pos, pos + len(c))
                    if not any(not (sp[1] <= u[0] or sp[0] >= u[1]) for u in spans):
                        spans.append(sp)
                        rf, amb = _resolve_ref(c, rel_map, bn_multi)
                        if rf != fid:
                            mentions.append((pos, c, rf, amb))
            mentions.sort(key=lambda x: x[0])
            if not mentions:
                continue
            if any(m[3] for m in mentions):
                for _, tok, _, amb in mentions:
                    if amb:
                        ambiguities.append({"source": f"{r['rel_path']}#L{lno}", "token": tok, "candidates": amb})
                continue
            valid = [(p, t, rf) for p, t, rf, _ in mentions if rf]
            if len(valid) >= 2 and valid[0][2] != valid[1][2]:
                f1, f2 = valid[0][2], valid[1][2]
                if re.search(r"(superseded\s+by|replaced\s+by|被.*?(?:替代|取代|覆盖))", low):
                    directives.append({"source_file": r["rel_path"], "source_locator": f"L{lno}", "relation": "administratively_supersedes", "ordered_pair": [f2, f1], "alias_label": None})
                elif re.search(r"(supersede[sd]?|replace[sd]?|替代|取代|覆盖)", low):
                    directives.append({"source_file": r["rel_path"], "source_locator": f"L{lno}", "relation": "administratively_supersedes", "ordered_pair": [f1, f2], "alias_label": None})
                elif re.search(r"(alias|same\s+as|renamed\s+from|duplicate\s+of|别名|副本|改名自)", low):
                    pair = [f2, f1] if re.search(r"(alias\s+of|duplicate\s+of|renamed\s+from|副本|改名自)", low) else [f1, f2]
                    directives.append({"source_file": r["rel_path"], "source_locator": f"L{lno}", "relation": "alias_of", "ordered_pair": pair, "alias_label": None})
            elif len(valid) == 1:
                f1 = valid[0][2]
                if re.search(r"(obsolete|deprecated|retracted|do\s+not\s+use|作废|废弃|淘汰|停用)", low):
                    directives.append({"source_file": r["rel_path"], "source_locator": f"L{lno}", "relation": "mark_obsolete", "ordered_pair": [f1, f1], "alias_label": None})
                elif re.search(r"(canonical|authoritative|active\s+record|现行|权威|正式定稿)", low):
                    directives.append({"source_file": r["rel_path"], "source_locator": f"L{lno}", "relation": "mark_canonical", "ordered_pair": [f1, f1], "alias_label": None})

    # Pre-collect P1 admin signals BEFORE byte-group representative selection (fixes B-P0-08!)
    admin_sup_raw = [(d["ordered_pair"][0], d["ordered_pair"][1], d) for d in directives if d["relation"] == "administratively_supersedes" and d.get("ordered_pair")]
    admin_obs = {d["ordered_pair"][0] for d in directives if d["relation"] == "mark_obsolete" and d.get("ordered_pair")}
    admin_can = {d["ordered_pair"][0] for d in directives if d["relation"] == "mark_canonical" and d.get("ordered_pair")}

    sha_groups: Dict[str, List[str]] = defaultdict(list)
    norm_hash: Dict[str, Optional[str]] = {}
    tok_sets: Dict[str, Set[str]] = {}
    for r in records:
        fid = r["file_id"]
        if r["readable"] and r["sha256"] and not r["sniff"].get("is_corrupt") and not r["sniff"].get("is_empty"):
            sha_groups[r["sha256"]].append(fid)
        ni = normalize_for_identity(texts.get(fid, ""))
        eligible_eq = (
            len(ni) >= 40
            and not truncated_by_fid.get(fid)
            and not bool(r.get("approximate_pdf_fallback"))
            and r["sniff"]["detected_kind"] not in ("zip", "tar", "gzip")
            and r.get("extraction_status") == "indexed"
        )
        norm_hash[fid] = sha256_text(ni) if eligible_eq else None
        tok_sets[fid] = set(tokenize_search(texts.get(fid, "")[:16000]))

    def _prio(fid: str, group_set: Optional[Set[str]] = None) -> Tuple[int, int, int, str]:
        low = by_id[fid]["rel_path"].lower()
        adm_rank = 0
        if fid in admin_can:
            adm_rank = -3
        elif group_set is not None:
            sup_peer = any(nw == fid and ol in group_set and ol != fid for nw, ol, _ in admin_sup_raw)
            sub_peer = any(ol == fid and nw in group_set and nw != fid for nw, ol, _ in admin_sup_raw)
            if sup_peer and not sub_peer:
                adm_rank = -2
            elif sub_peer and not sup_peer:
                adm_rank = 3
        pen = 2 if any(k in low for k in ("backup", "copy", "old", "dup", "alias", "副本", "备份", "(1)")) else 0
        return (adm_rank, pen, len(by_id[fid]["rel_path"]), by_id[fid]["rel_path"])

    exact_dup_of: Dict[str, str] = {}
    exact_groups: List[Dict[str, Any]] = []
    for digest, fids in sorted(sha_groups.items()):
        if len(fids) > 1:
            gset = set(fids)
            ordered = sorted(fids, key=lambda x: _prio(x, gset))
            for d in ordered[1:]:
                exact_dup_of[d] = ordered[0]
            exact_groups.append({"sha256": digest, "representative": ordered[0], "duplicates": ordered[1:], "paths": [by_id[x]["rel_path"] for x in ordered]})

    def _proj(fid: str) -> str:
        return exact_dup_of.get(fid, fid)

    admin_sup = []
    for nw, ol, d in admin_sup_raw:
        pnw, pol = _proj(nw), _proj(ol)
        if pnw != pol:
            admin_sup.append((pnw, pol, d))
    admin_can_proj = {_proj(x) for x in admin_can}
    admin_obs_proj = {x for x in admin_obs if x not in exact_dup_of}

    nh_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fid = r["file_id"]
        if fid not in exact_dup_of and norm_hash.get(fid):
            nh_groups[norm_hash[fid]].append(fid)
    alt_rep_of: Dict[str, str] = {}
    for nh, fids in sorted(nh_groups.items()):
        if len(fids) > 1:
            gset = set(fids)
            ordered = sorted(fids, key=lambda x: _prio(x, gset))
            for a in ordered[1:]:
                alt_rep_of[a] = ordered[0]

    parent = {r["file_id"]: r["file_id"] for r in records}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for d, p in exact_dup_of.items():
        union(d, p)
    for a, p in alt_rep_of.items():
        union(a, p)
    for d in directives:
        if d["relation"] in ("administratively_supersedes", "alias_of") and d.get("ordered_pair"):
            a, b = d["ordered_pair"]
            if a in by_id and b in by_id:
                union(a, b)

    eligible = [
        r["file_id"]
        for r in sorted(records, key=lambda x: x["file_id"])
        if r["readable"]
        and not r["sniff"].get("is_corrupt")
        and not r["sniff"].get("is_empty")
        and r["sniff"]["detected_kind"] not in ("zip", "tar", "gzip", "csv", "tsv", "xlsx")
        and not doc_meta[r["file_id"]]["is_admin_note"]
    ]
    similarity_candidates: List[Dict[str, Any]] = []
    for i in range(len(eligible)):
        for j in range(i + 1, len(eligible)):
            fa, fb = eligible[i], eligible[j]
            if find(fa) == find(fb):
                continue
            doi_a = (doc_meta[fa]["doi"] or "").strip().lower()
            doi_b = (doc_meta[fb]["doi"] or "").strip().lower()
            if doi_a and doi_b:
                if doi_a == doi_b:
                    union(fa, fb)
                continue
            ta = re.sub(r"\s+", " ", (doc_meta[fa]["title"] or "").lower()).strip()
            tb = re.sub(r"\s+", " ", (doc_meta[fb]["title"] or "").lower()).strip()
            sa, sb = tok_sets[fa], tok_sets[fb]
            jacc = len(sa & sb) / len(sa | sb) if (sa and sb) else 0.0
            stem_a = _normalize_stem(by_id[fa]["filename"])
            stem_b = _normalize_stem(by_id[fb]["filename"])
            # Strong auto-union ONLY on identical non-generic title (with shared wording or same stem) or same normalized stem + high overlap!
            # Moderate Jaccard similarity (e.g. shared lab template across independent reports) is surfaced as a candidate, NOT auto-merged into fork_conflict!
            if len(ta) >= 12 and ta == tb and (jacc >= 0.35 or (len(stem_a) >= 4 and stem_a == stem_b)):
                union(fa, fb)
                continue
            if len(stem_a) >= 4 and stem_a == stem_b and jacc >= 0.40:
                union(fa, fb)
                continue
            if jacc >= 0.85 and len(sa) >= 25 and len(sb) >= 25:
                union(fa, fb)
                continue
            if jacc >= 0.42:
                similarity_candidates.append({
                    "file_a": by_id[fa]["rel_path"],
                    "file_b": by_id[fb]["rel_path"],
                    "file_id_a": fa,
                    "file_id_b": fb,
                    "jaccard_similarity": round(jacc, 3),
                    "note": "Shared wording/template candidate; kept as separate documents unless explicitly linked by admin notes or version_decisions.",
                })

    doc_map: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        doc_map[find(r["file_id"])].append(r["file_id"])

    documents: List[Dict[str, Any]] = []
    file_vinfo: Dict[str, Dict[str, Any]] = {}
    alias_to_docs: Dict[str, List[str]] = defaultdict(list)
    warnings: List[Dict[str, Any]] = []

    for idx, root in enumerate(sorted(doc_map.keys()), 1):
        doc_id = f"DOC-{idx:03d}"
        members = sorted(doc_map[root])
        substantive = [m for m in members if m not in exact_dup_of and m not in alt_rep_of]
        edges: List[Dict[str, Any]] = []
        aliases: List[str] = []

        def add_alias(s: str) -> None:
            sl = s.strip().lower()
            if not sl:
                return
            if s not in aliases:
                aliases.append(s)
            if doc_id not in alias_to_docs[sl]:
                alias_to_docs[sl].append(doc_id)
            bn = pathlib.PurePosixPath(sl).name
            if bn != sl and doc_id not in alias_to_docs[bn]:
                alias_to_docs[bn].append(doc_id)

        add_alias(doc_id)
        for m in members:
            add_alias(m)
            add_alias(by_id[m]["rel_path"])
            add_alias(by_id[m]["filename"])
            if m in exact_dup_of:
                edges.append({"from_id": exact_dup_of[m], "to_id": m, "relation": "exact_duplicate_of"})
            elif m in alt_rep_of:
                edges.append({"from_id": alt_rep_of[m], "to_id": m, "relation": "alternate_representation_of"})
        for d in directives:
            if d["relation"] == "alias_of" and d.get("ordered_pair") and _proj(d["ordered_pair"][0]) in members:
                if d.get("alias_label"):
                    add_alias(d["alias_label"])

        sup_by: Dict[str, List[str]] = defaultdict(list)
        sup_of: Dict[str, List[str]] = defaultdict(list)
        cycle_detected = False

        def _reach(src_n: str, tgt_n: str) -> bool:
            seen_r: Set[str] = set()
            st_r = [src_n]
            while st_r:
                c = st_r.pop()
                if c == tgt_n:
                    return True
                if c in seen_r:
                    continue
                seen_r.add(c)
                st_r.extend(sup_of.get(c, []))
            return False

        for nw, ol, d in admin_sup:
            if nw in members and ol in members and nw != ol:
                if _reach(ol, nw):
                    cycle_detected = True
                    continue
                if ol not in sup_of[nw]:
                    sup_of[nw].append(ol)
                    sup_by[ol].append(nw)
                    edges.append({"from_id": nw, "to_id": ol, "relation": "administratively_supersedes", "signals": [f"P1:{d['source_file']}@{d['source_locator']}"]})

        valid_sub = [m for m in substantive if by_id[m]["readable"] and not by_id[m]["sniff"].get("is_corrupt") and not by_id[m]["sniff"].get("is_empty")]
        p1_has = any(nw in valid_sub and ol in valid_sub for nw, ol, _ in admin_sup)
        maximal = [m for m in valid_sub if not sup_by.get(m) and m not in admin_obs_proj]
        p1_marked_can = [m for m in maximal if m in admin_can_proj]

        # P1 explicit mark_canonical ALWAYS takes precedence BEFORE P2 internal version (fixes B-P0-08!)
        if len(maximal) >= 2 and not p1_has and len(p1_marked_can) != 1 and not cycle_detected:
            p2 = {}
            for m in maximal:
                is_dr = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1200] + " " + by_id[m]["filename"]), re.IGNORECASE))
                p2[m] = (0 if is_dr else 1, _parse_ver_tuple(doc_meta[m]["internal_version"]) or (0,), doc_meta[m]["document_date"] or "")
            for i in range(len(maximal)):
                for j in range(i + 1, len(maximal)):
                    a, b = maximal[i], maximal[j]
                    if p2[a] != p2[b]:
                        nw, ol = (a, b) if p2[a] > p2[b] else (b, a)
                        if not _reach(ol, nw) and ol not in sup_of[nw]:
                            sup_of[nw].append(ol)
                            sup_by[ol].append(nw)
                            edges.append({"from_id": nw, "to_id": ol, "relation": "content_revision_of", "signals": ["P2_internal_version_or_date"]})
            maximal = [m for m in valid_sub if not sup_by.get(m) and m not in admin_obs_proj]

        canonical_id: Optional[str] = None
        fork_conflict = False
        if cycle_detected:
            fork_conflict = True
            canonical_id = None
            for i in range(len(valid_sub)):
                for j in range(i + 1, len(valid_sub)):
                    edges.append({"from_id": valid_sub[i], "to_id": valid_sub[j], "relation": "conflicts_with", "signals": ["contradictory_admin_cycle"]})
        elif len(p1_marked_can) == 1:
            canonical_id = p1_marked_can[0]
            for other in maximal:
                if other != canonical_id and other not in sup_of[canonical_id]:
                    sup_of[canonical_id].append(other)
                    sup_by[other].append(canonical_id)
                    edges.append({"from_id": canonical_id, "to_id": other, "relation": "administratively_supersedes", "signals": ["P1_mark_canonical"]})
        elif len(maximal) == 1:
            canonical_id = maximal[0]
        elif len(maximal) >= 2:
            fork_conflict = True
            canonical_id = None
            for i in range(len(maximal)):
                for j in range(i + 1, len(maximal)):
                    edges.append({"from_id": maximal[i], "to_id": maximal[j], "relation": "conflicts_with"})

        for m in members:
            r = by_id[m]
            is_dr = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1200] + " " + r["filename"]), re.IGNORECASE))
            if not r["readable"] or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
                vs, sb = "unreadable_or_corrupt", None
            elif m in exact_dup_of:
                vs, sb = "exact_duplicate_alias", exact_dup_of[m]
            elif m in alt_rep_of:
                vs, sb = "alternate_representation_alias", alt_rep_of[m]
            elif m in admin_obs_proj and not sup_by.get(m):
                vs, sb = "obsolete_no_replacement", None
            elif fork_conflict and (m in maximal or cycle_detected):
                vs, sb = "fork_conflict", None
            elif m == canonical_id:
                vs, sb = "canonical_current", None
            elif sup_by.get(m):
                vs, sb = ("draft_or_preprint" if is_dr else "superseded"), sup_by[m][0]
            else:
                vs, sb = ("draft_or_preprint" if is_dr else "superseded"), canonical_id
            file_vinfo[m] = {"document_id": doc_id, "version_status": vs, "canonical_file_id": canonical_id, "superseded_by": sb}

        documents.append({
            "document_id": doc_id,
            "canonical_file_id": canonical_id,
            "canonical_path": by_id[canonical_id]["rel_path"] if canonical_id else None,
            "member_count": len(members),
            "fork_conflict": fork_conflict,
            "aliases": aliases,
            "members": [{"file_id": m, "rel_path": by_id[m]["rel_path"], "version_status": file_vinfo[m]["version_status"], "superseded_by": file_vinfo[m]["superseded_by"], "sha256_prefix": (by_id[m]["sha256"] or "")[:12]} for m in members],
            "edges": edges,
        })

    return {
        "documents": documents,
        "families": documents,
        "file_version_info": file_vinfo,
        "alias_to_docs": dict(alias_to_docs),
        "exact_duplicate_groups": exact_groups,
        "admin_directives": directives,
        "similarity_candidates": similarity_candidates,
        "ambiguities": ambiguities,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Phase 2: Clean Deduplicated 5-Pool Hybrid Retriever with Alias Forwarding
# ---------------------------------------------------------------------------

class HybridFivePoolRetriever:
    """Clean BM25 (deduplicated IDF) + alias forwarding + bilingual bridge + 5 evidence pools."""

    def __init__(self, chunks: List[Dict[str, Any]], records: List[Dict[str, Any]], lineage: Dict[str, Any], config: Optional[Dict[str, Any]] = None):
        cfg = config or _load_retrieval_config()
        bm25_cfg = cfg.get("bm25") or {}
        weights = cfg.get("scoring_weights") or {}
        limits = cfg.get("dual_pool_limits") or {}
        abst = cfg.get("abstention_thresholds") or {}

        self.records = records
        self.lineage = lineage
        self.k1 = float(bm25_cfg.get("k1", 1.5))
        self.b = float(bm25_cfg.get("b", 0.75))
        self.anchor_weight = float(weights.get("exact_technical_anchor_bonus", 2.5))
        self.path_weight = float(weights.get("path_and_alias_overlap_bonus", 1.2))
        self.cov_weight = float(weights.get("query_term_coverage_bonus", 1.2))
        self.top_k_current = int(limits.get("top_k_canonical", 6))
        self.top_k_historical = int(limits.get("top_k_historical_superseded", 4))
        self.top_k_conflict = int(limits.get("top_k_conflicting", 4))
        self.top_k_admin = int(limits.get("top_k_admin_notes", 4))
        self.max_per_doc = int(limits.get("max_chunks_per_file", 3))
        self.min_score = float(abst.get("min_top_canonical_score", 2.0))
        self.min_cov = float(abst.get("min_term_coverage_without_anchors", 0.25))

        self.docs_by_id = {d["document_id"]: d for d in lineage.get("documents", [])}
        self.alias_to_docs: Dict[str, List[str]] = lineage.get("alias_to_docs") or {}

        rec_by_id = {r["file_id"]: r for r in records}
        # Exclude exact_duplicate_alias AND ineligible/corrupt/unauthorized/disclosure-restricted files BEFORE computing BM25!
        self.indexed_chunks: List[Dict[str, Any]] = [
            ch
            for ch in chunks
            if ch.get("version_status") not in ("exact_duplicate_alias", "unreadable_or_corrupt")
            and rec_by_id.get(ch["file_id"], {}).get("readable", True)
            and rec_by_id.get(ch["file_id"], {}).get("authorized_for_processing", True)
            and rec_by_id.get(ch["file_id"], {}).get("authorized_for_disclosure", True)
            and not rec_by_id.get(ch["file_id"], {}).get("sniff", {}).get("is_corrupt", False)
        ]
        self.doc_tokens: List[Counter] = []
        self.content_tokens: List[Counter] = []
        self.doc_lens: List[int] = []
        self.doc_anchors: List[Set[str]] = []
        self.df: Counter = Counter()

        for ch in self.indexed_chunks:
            doc = self.docs_by_id.get(ch.get("document_id", ""), {})
            aliases_str = " ".join(doc.get("aliases") or [])
            content_toks = tokenize_search(f"{ch.get('section') or ''} {ch.get('normalized_search_text') or ch['text']}", expand_bilingual=False)
            toks = tokenize_search(f"{ch['rel_path']} {aliases_str}", expand_bilingual=False) + content_toks
            c = Counter(toks)
            self.doc_tokens.append(c)
            self.content_tokens.append(Counter(content_toks))
            self.doc_lens.append(len(toks))
            self.doc_anchors.append(set(extract_technical_signals(ch.get("raw_text") or ch["text"])))
            for t in c.keys():
                self.df[t] += 1

        self.N = len(self.indexed_chunks)
        self.avgdl = (sum(self.doc_lens) / self.N) if self.N else 1.0

    def search(self, query: str, is_historical_scope: bool = False) -> Dict[str, Any]:
        # Original query tokens (for true coverage) + bilingual bridged tokens (for cross-lingual recall!)
        orig_toks = set(tokenize_search(query, expand_bilingual=False))
        exp_toks = set(tokenize_search(query, expand_bilingual=True))
        q_anchors = set(extract_technical_signals(query))
        q_low = query.lower()

        # Layer 1: Direct alias / filename / document forwarding (for ROUTING, kept separate from factual support!)
        alias_matched_docs: Dict[str, List[str]] = defaultdict(list)
        alias_toks_in_query: Set[str] = set()
        for ak, dids in self.alias_to_docs.items():
            if len(ak) >= 4 and ak in q_low:
                alias_toks_in_query.update(tokenize_search(ak, expand_bilingual=False))
                for did in dids:
                    alias_matched_docs[did].append(ak)
        substantive_orig_toks = (orig_toks - alias_toks_in_query) or orig_toks

        scored: List[Tuple[float, Dict[str, Any], Dict[str, Any]]] = []
        for idx, ch in enumerate(self.indexed_chunks):
            tf_map = self.doc_tokens[idx]
            content_tf = self.content_tokens[idx]
            dl = self.doc_lens[idx]
            bm25 = 0.0
            content_bm25 = 0.0
            matched_exp: List[str] = []
            matched_content: List[str] = []
            for qt in exp_toks:
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                matched_exp.append(qt)
                df = self.df.get(qt, 0)
                idf = math.log(1.0 + (self.N - df + 0.5) / (df + 0.5))
                w = 1.0 if qt in orig_toks else 0.75
                term_sc = w * idf * (tf * (self.k1 + 1.0)) / (tf + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl))
                bm25 += term_sc
                ctf = content_tf.get(qt, 0)
                if ctf > 0 and (qt in substantive_orig_toks or qt not in orig_toks):
                    matched_content.append(qt)
                    content_bm25 += w * idf * (ctf * (self.k1 + 1.0)) / (ctf + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl))

            anchor_hits = sorted(q_anchors & self.doc_anchors[idx])
            anchor_bonus = self.anchor_weight * len(anchor_hits)

            doc_id = ch.get("document_id", "")
            ahits = alias_matched_docs.get(doc_id, [])
            # Moderate routing bonus so alias forwarding surfaces the doc without faking factual support!
            alias_bonus = 3.0 * min(2, len(ahits))

            path_overlap = len(orig_toks & set(tokenize_search(ch["rel_path"], expand_bilingual=False)))
            path_bonus = self.path_weight * path_overlap

            # Decouple factual content coverage from filename/alias routing!
            content_cov = min(1.0, len(set(matched_content)) / max(1, len(substantive_orig_toks)))
            eff_cov = min(1.0, len(set(matched_exp)) / max(1, len(orig_toks)))
            total = bm25 + anchor_bonus + alias_bonus + path_bonus + self.cov_weight * eff_cov

            if total > 0.08 or ahits:
                scored.append((
                    round(total, 4),
                    ch,
                    {
                        "bm25": round(bm25, 4),
                        "content_bm25": round(content_bm25, 4),
                        "anchor_hits": anchor_hits,
                        "alias_forwarded": ahits,
                        "term_coverage": round(eff_cov, 3),
                        "content_term_coverage": round(content_cov, 3),
                        "matched_terms": sorted(matched_exp)[:15],
                    },
                ))

        scored.sort(key=lambda x: x[0], reverse=True)

        # Partition cleanly into 5 SEPARATE pools with per-file diversity cap!
        current_pool: List[Dict[str, Any]] = []
        historical_pool: List[Dict[str, Any]] = []
        conflicting_pool: List[Dict[str, Any]] = []
        admin_pool: List[Dict[str, Any]] = []
        per_file_cnt: Counter = Counter()

        def pack(sc: float, ch: Dict[str, Any], bd: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "score": sc,
                "breakdown": bd,
                "evidence_id": ch["evidence_id"],
                "chunk_id": ch["chunk_id"],
                "file_id": ch["file_id"],
                "document_id": ch["document_id"],
                "rel_path": ch["rel_path"],
                "sha256_prefix": ch["sha256_prefix"],
                "version_label": ch["version_label"],
                "version_status": ch["version_status"],
                "superseded_by": ch["superseded_by"],
                "page": ch["page"],
                "section": ch["section"],
                "paragraph_index": ch["paragraph_index"],
                "line_range": ch["line_range"],
                "sheet_name": ch.get("sheet_name"),
                "row_number": ch.get("row_number"),
                "locator": ch["locator"],
                "ocr_derived": ch["ocr_derived"],
                "raw_text": ch["raw_text"],
            }

        for sc, ch, bd in scored:
            fid = ch["file_id"]
            if per_file_cnt[fid] >= self.max_per_doc:
                continue
            vs = ch.get("version_status")
            if ch.get("is_admin_note"):
                if len(admin_pool) < self.top_k_admin:
                    admin_pool.append(pack(sc, ch, bd))
                    per_file_cnt[fid] += 1
            elif vs == "fork_conflict":
                if len(conflicting_pool) < self.top_k_conflict:
                    conflicting_pool.append(pack(sc, ch, bd))
                    per_file_cnt[fid] += 1
            elif vs == "canonical_current":
                if len(current_pool) < self.top_k_current:
                    current_pool.append(pack(sc, ch, bd))
                    per_file_cnt[fid] += 1
            else:
                if len(historical_pool) < self.top_k_historical:
                    historical_pool.append(pack(sc, ch, bd))
                    per_file_cnt[fid] += 1

        # Pool 5: Blocked materials matching query (includes disclosure_restricted, no_text & partial_scanned_no_text!)
        blocked_pool: List[Dict[str, Any]] = []
        for r in self.records:
            if (
                not r["readable"]
                or not r.get("authorized_for_disclosure", True)
                or r["sniff"].get("is_corrupt")
                or r["extraction_status"] in ("scanned_no_text", "partial_scanned_no_text", "no_text", "failed", "permission_denied", "broken_symlink", "symlink_outside_scope", "disclosure_restricted")
            ):
                safe_title = "" if not r.get("authorized_for_disclosure", True) else (r.get("metadata", {}).get("title") or "")
                rtoks = set(tokenize_search(r["rel_path"] + " " + safe_title, expand_bilingual=False))
                ov = sorted(orig_toks & rtoks)
                if ov or (r["filename"].lower() in q_low):
                    blocked_pool.append({
                        "file_id": r["file_id"],
                        "rel_path": r["rel_path"],
                        "extraction_status": r["extraction_status"],
                        "posix_mode": r["posix_mode"],
                        "authorized_for_disclosure": r.get("authorized_for_disclosure", True),
                        "matched_query_terms": ov,
                    })

        cur_docs = {h["document_id"] for h in current_pool[:4]}
        hist_docs = {h["document_id"] for h in historical_pool[:4]}
        sup_overlap = sorted(cur_docs & hist_docs)
        fork_docs = sorted({h["document_id"] for h in conflicting_pool})

        top_pool = current_pool + conflicting_pool + admin_pool + (historical_pool if is_historical_scope else [])
        max_sc = max([h["score"] for h in top_pool], default=0.0)
        max_content_sc = max([h["breakdown"].get("content_bm25", 0.0) for h in top_pool[:4]], default=0.0)
        max_content_cov = max([h["breakdown"].get("content_term_coverage", 0.0) for h in top_pool[:4]], default=0.0)
        top_factual_anchors = sum(len(h["breakdown"]["anchor_hits"]) for h in top_pool[:3])
        # Alias routing alone NEVER suppresses low_evidence_abstention_candidate!
        low_evidence = (max_content_sc < 0.8 and top_factual_anchors == 0) or (max_content_cov < self.min_cov and top_factual_anchors == 0)

        return {
            "query": query,
            "current_evidence": current_pool,
            "historical_evidence": historical_pool,
            "conflicting_evidence": conflicting_pool,
            "administrative_evidence": admin_pool,
            "blocked_materials": blocked_pool,
            "alerts": {
                "access_or_format_blocked": blocked_pool,
                "version_supersession_overlap_documents": sup_overlap,
                "fork_conflict_documents": fork_docs,
                "low_evidence_abstention_candidate": low_evidence,
                "top_score": max_sc,
                "top_content_score": round(max_content_sc, 4),
                "top_term_coverage": round(max_content_cov, 3),
            },
        }


# ---------------------------------------------------------------------------
# Compact Deduplicated Evidence Bank + Streamlined QA Dossier (v3.0)
# ---------------------------------------------------------------------------

def build_qa_dossier(contract: Dict[str, Any], corpus: Dict[str, Any], retrievals: List[Dict[str, Any]]) -> str:
    lines: List[str] = [
        f"# Grounded QA Evidence Dossier (v3.0) — `{contract['case_id']}`",
        "",
        "## 1. Native Workorder Contract & Corpus Map",
        f"- `case_id`: `{contract['case_id']}` | `additionalProperties`: `{contract.get('additional_properties_allowed', True)}`",
        f"- `required_fields`: `{json.dumps(contract['output_contract_fields'], ensure_ascii=False)}` | `field_types`: `{json.dumps(contract.get('output_contract_types') or {}, ensure_ascii=False)}`",
        f"- `required_output_files`: `{json.dumps(contract.get('required_output_files') or [], ensure_ascii=False)}`",
        f"- Corpus: **{len(corpus['records'])}** files | **{len(corpus['chunks'])}** evidence units (`E0001..E{len(corpus['chunks']):04d}`) | **{len(contract['questions'])}** questions",
    ]
    if contract.get("output_contract_raw") is not None:
        raw_c = json.dumps(contract["output_contract_raw"], ensure_ascii=False)
        lines.append(f"- `native_output_contract_raw`: `{raw_c[:1200]}`" + (" ..." if len(raw_c) > 1200 else ""))
    if contract.get("suggested_task_items"):
        lines.append(f"- Advisory `task.md` instructions (NOT forced as QA answers unless required): `{json.dumps([x['text'] for x in contract['suggested_task_items'][:8]], ensure_ascii=False)}`")

    lines.append("\n### Document Identity & Version Map")
    for doc in corpus["lineage"]["documents"]:
        lines.append(f"- **{doc['document_id']}** | Canonical=`{doc['canonical_path']}` | ForkConflict=`{doc['fork_conflict']}` | Aliases=`{doc['aliases'][:5]}`")
        for m in doc["members"]:
            r = next(x for x in corpus["records"] if x["file_id"] == m["file_id"])
            md = r.get("metadata") or {}
            disc = "" if r.get("authorized_for_disclosure", True) else " | DISCLOSURE_RESTRICTED"
            lines.append(
                f"  - `{r['file_id']}` `{r['rel_path']}` | `{r['version_label']}` (`{r['version_status']}`) | "
                f"kind=`{r['sniff']['detected_kind']}` | perm=`{r['posix_mode']}` | status=`{r['extraction_status']}`{disc} | title=`{md.get('title')}`"
            )
    if corpus["lineage"].get("similarity_candidates"):
        lines.append("\n### Similarity Review Candidates (Kept Separate Unless Linked)")
        for sc in corpus["lineage"]["similarity_candidates"][:10]:
            lines.append(f"- `{sc['file_a']}` <-> `{sc['file_b']}` (Jaccard={sc['jaccard_similarity']})")

    admin_recs = [r for r in corpus["records"] if r["readable"] and r.get("authorized_for_disclosure", True) and r.get("metadata", {}).get("is_admin_note")]
    if admin_recs:
        lines.append("\n## 2. Administrative Version Notes & Alias Tables")
        for ar in admin_recs:
            raw_adm = (corpus["texts"].get(ar["file_id"], "") or "").strip()
            lines.append(f"### `{ar['rel_path']}` (`{ar['file_id']}`, len={len(raw_adm)} chars)")
            lines.append("```text")
            if len(raw_adm) > 6000:
                lines.append(raw_adm[:6000])
                lines.append(f"\n[TRUNCATED at 6000/{len(raw_adm)} chars — inspect remaining with: --read-doc {ar['file_id']} --char-offset 6000 --max-chars 6000]")
            else:
                lines.append(raw_adm)
            lines.append("```")

    # Collect UNIQUE retrieved evidence cards ONCE across all questions to avoid 5x raw-text repetition!
    unique_evidence: Dict[str, Dict[str, Any]] = {}
    lines.append("\n## 3. Question-by-Question Evidence Pointers (See Deduplicated Evidence Bank Below)")
    for item in retrievals:
        qid, q, ret = item["question_id"], item["question"], item["retrieval"]
        al = ret["alerts"]
        comp_tag = "" if item.get("is_compulsory", True) else " [optional/fallback]"
        lines.append(f"\n### {qid} (`{item['question_type']}`{comp_tag}): {q}")
        lines.append(
            f"- **Alerts**: `low_evidence={al['low_evidence_abstention_candidate']}` "
            f"(content_score={al.get('top_content_score')}, content_cov={al['top_term_coverage']}) | "
            f"`supersession_overlap={al['version_supersession_overlap_documents']}` | "
            f"`fork_conflicts={al['fork_conflict_documents']}` | "
            f"`blocked={[b['rel_path'] for b in al['access_or_format_blocked']]}`"
        )
        for pool_label, pool_key, cap in (
            ("Current", "current_evidence", 4),
            ("Conflicting", "conflicting_evidence", 4),
            ("Admin", "administrative_evidence", 3),
            ("Historical", "historical_evidence", 3),
        ):
            hits = (ret.get(pool_key) or [])[:cap]
            if not hits:
                continue
            ptrs = []
            for h in hits:
                eid = h["evidence_id"]
                if eid not in unique_evidence:
                    unique_evidence[eid] = h
                alias_tag = " [alias]" if h["breakdown"].get("alias_forwarded") else ""
                ptrs.append(f"`{eid}` (`{h['rel_path']}`, `{h['version_label']}`, `{h['locator']}`, sc={h['score']}{alias_tag})")
            lines.append(f"- **{pool_label}**: " + "; ".join(ptrs))
        if ret["blocked_materials"]:
            lines.append(f"- **Blocked**: `{json.dumps(ret['blocked_materials'], ensure_ascii=False)}`")

    if unique_evidence:
        lines.append("\n## 4. Deduplicated Evidence Bank (Each Retrieved `evidence_id` Shown Once)")
        for eid in sorted(unique_evidence.keys()):
            h = unique_evidence[eid]
            lines.append(f"\n### `{eid}` — `{h['rel_path']}` | `{h['version_label']}` (`{h['version_status']}`) | `{h['locator']}`")
            raw_h = h["raw_text"]
            lines.append("```text")
            if len(raw_h) > 900:
                lines.append(raw_h[:900])
                lines.append(f"[TRUNCATED at 900/{len(raw_h)} chars — use --read-doc {eid} --offset 900]")
            else:
                lines.append(raw_h)
            lines.append("```")

    lines.append("""
## 5. Flexible Stage-2 Answer Draft (`/app/work/grounded_answers.json`)
Write concise answers citing `evidence_id` (omitting `quote_anchor` quotes the entire evidence chunk cleanly!). Shorthand AND full multi-claim formats are BOTH supported:
```json
{
  "answers": [
    {
      "id": "Q1",
      "answer": "Concise grounded answer citing file, version, and coordinate.",
      "evidence": ["E0012"]
    },
    {
      "id": "Q2",
      "answer": "Exposure changed from 20 ms (v1) to 30 ms (v2).",
      "evidence": [
        {"id": "E0008", "role": "historical_comparison"},
        {"id": "E0010", "role": "primary_evidence"}
      ]
    },
    {
      "id": "Q3",
      "support_status": "insufficient_or_absent",
      "answer": "The library does not report ambient humidity.",
      "missing": "Ambient humidity measurements",
      "searched": ["All supplied documents"]
    }
  ],
  "version_decisions": [],
  "contract_field_values": {},
  "native_result": null
}
```
*(Put any case-required `output_contract` fields in `contract_field_values`, or supply an exact closed-schema `result.json` object in `native_result` when `case.json` defines a custom non-standard shape!)*""")
    return "\n".join(lines) + "\n"


def run_stage1(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    op_log = output_dir / "operation_log.jsonl"
    ret_trace = output_dir / "retrieval_trace.jsonl"
    for p in (op_log, ret_trace):
        if p.exists():
            p.unlink()

    tools = detect_available_tools()
    contract = parse_qa_case_and_questions(input_dir)

    # Checkpoint 0: Immediate atomic partial result.json
    write_json_atomic(output_dir / "result.json", {
        "case_id": contract["case_id"], "status": "partial", "stage": "checkpoint_0_questions_parsed",
        "generated_at": utc_now_iso(), "summary": {"questions_discovered": len(contract["questions"])},
        "answers": [], "artifacts": {}, "sources": [], "uncertainty": [{"code": "IN_PROGRESS", "detail": "Indexing corpus"}], "change_records": [],
    })
    append_jsonl(op_log, {"event": "kb_checkpoint_0", "case_id": contract["case_id"], "questions": len(contract["questions"]), "tools": tools})
    append_jsonl(ret_trace, {"event": "retrieval_session_start", "case_id": contract["case_id"], "questions_discovered": len(contract["questions"]), "recorded_at": utc_now_iso()})

    corpus = audit_and_index_corpus(input_dir, op_log)
    retriever = HybridFivePoolRetriever(corpus["chunks"], corpus["records"], corpus["lineage"])

    retrievals: List[Dict[str, Any]] = []
    for qobj in contract["questions"]:
        ret = retriever.search(qobj["question"], is_historical_scope=bool(qobj.get("is_historical_scope")))
        retrievals.append({
            "question_id": qobj["question_id"],
            "original_id": qobj["original_id"],
            "question_type": qobj["question_type"],
            "is_compulsory": bool(qobj.get("is_compulsory", True)),
            "question": qobj["question"],
            "source_locator": qobj["source_locator"],
            "retrieval": ret,
        })
        append_jsonl(ret_trace, {
            "event": "retrieve",
            "question_id": qobj["question_id"],
            "question": qobj["question"],
            "alerts": ret["alerts"],
            "top_current": [{"evidence_id": h["evidence_id"], "rel_path": h["rel_path"], "locator": h["locator"], "score": h["score"]} for h in ret["current_evidence"][:4]],
            "top_conflicting": [{"evidence_id": h["evidence_id"], "rel_path": h["rel_path"], "locator": h["locator"], "score": h["score"]} for h in ret["conflicting_evidence"][:2]],
        })

    # Write Stage-1 index, inventory, hashes, tree & metadata CSV
    inv_doc = {
        "schema_version": "research-kb-grounded-qa/v2",
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools_detected": tools,
        "ocr_budget": corpus["ocr_budget"],
        "empty_directories": corpus["empty_dirs"],
        "total_discovered": len(corpus["records"]),
        "total_chunks_indexed": len(corpus["chunks"]),
        "files": [{k: v for k, v in r.items() if k != "abs_path"} for r in corpus["records"]],
    }
    write_json_atomic(output_dir / "corpus_inventory.json", inv_doc)
    write_json_atomic(output_dir / "version_lineage.json", {"case_id": contract["case_id"], "generated_at": utc_now_iso(), **corpus["lineage"]})
    write_json_atomic(output_dir / "evidence_index.json", {"case_id": contract["case_id"], "generated_at": utc_now_iso(), "chunk_count": len(corpus["chunks"]), "chunks": corpus["chunks"]})
    write_json_atomic(output_dir / "retrieval_candidates.json", {"case_id": contract["case_id"], "generated_at": utc_now_iso(), "question_count": len(retrievals), "retrievals": retrievals})
    write_json_atomic(output_dir / "exceptions_and_recovery.json", {"case_id": contract["case_id"], "generated_at": utc_now_iso(), "total_exceptions": len(corpus["exceptions"]), "exceptions": corpus["exceptions"], "version_warnings": corpus["lineage"]["warnings"]})

    sha_lines = [f"{r['sha256']}  {r['rel_path']}" for r in corpus["records"] if r.get("readable") and r.get("sha256")]
    write_text_atomic(output_dir / "SHA256SUMS.txt", "\n".join(sorted(sha_lines)) + ("\n" if sha_lines else ""))
    tree_lines = ["corpus/"] + [f"  {r['rel_path']}  [{r['sniff'].get('detected_kind')} | perm={r['posix_mode']} | {r['version_status']} | chunks={r.get('chunk_count', 0)}]" for r in sorted(corpus["records"], key=lambda x: x["rel_path"])] + [f"  {ed}/  [EMPTY_DIR]" for ed in sorted(corpus["empty_dirs"])]
    write_text_atomic(output_dir / "directory_tree.txt", "\n".join(tree_lines) + "\n")

    tmp_csv = output_dir / f".metadata_catalog.csv.tmp.{os.getpid()}"
    with tmp_csv.open("w", encoding="utf-8", newline="") as cf:
        cols = ["file_id", "document_id", "rel_path", "detected_kind", "readable", "posix_mode", "size_bytes", "sha256", "version_label", "version_status", "superseded_by", "chunk_count", "title", "document_date", "doi"]
        w = csv.DictWriter(cf, fieldnames=cols)
        w.writeheader()
        for r in corpus["records"]:
            md = r.get("metadata") or {}
            w.writerow({
                "file_id": r["file_id"], "document_id": r.get("document_id", ""), "rel_path": r["rel_path"],
                "detected_kind": r["sniff"].get("detected_kind", ""), "readable": r["readable"], "posix_mode": r["posix_mode"],
                "size_bytes": r["size_bytes"], "sha256": r.get("sha256") or "", "version_label": r.get("version_label", ""),
                "version_status": r.get("version_status", ""), "superseded_by": r.get("superseded_by") or "",
                "chunk_count": r.get("chunk_count", 0), "title": md.get("title") or "", "document_date": md.get("document_date") or "", "doi": md.get("doi") or "",
            })
    os.replace(tmp_csv, output_dir / "metadata_catalog.csv")

    replay_src = SCRIPT_DIR / "replay_qa.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_qa.py")

    write_json_atomic(output_dir / "kb_contract_snapshot.json", {
        "case_id": contract["case_id"],
        "output_contract_fields": contract["output_contract_fields"],
        "output_contract_all_properties": contract.get("output_contract_all_properties") or contract["output_contract_fields"],
        "output_contract_types": contract.get("output_contract_types") or {},
        "output_contract_nullable": contract.get("output_contract_nullable") or {},
        "additional_properties_allowed": bool(contract.get("additional_properties_allowed", True)),
        "required_output_files": contract.get("required_output_files") or [],
        "questions": [
            {
                "question_id": q["question_id"],
                "original_id": q["original_id"],
                "question": q["question"],
                "is_compulsory": bool(q.get("is_compulsory", True)),
                "is_historical_scope": bool(q.get("is_historical_scope")),
                "source_locator": q["source_locator"],
            }
            for q in contract["questions"]
        ],
    })
    write_json_atomic(work_dir / "kb_state.json", {
        "case_id": contract["case_id"], "input_dir": str(input_dir), "output_dir": str(output_dir),
        "contract": contract, "tools": tools,
    })
    write_text_atomic(work_dir / "qa_dossier.md", build_qa_dossier(contract, corpus, retrievals))

    # Checkpoint 2: Stage 1 complete (honest partial until Stage 3 answers & 8-gate pass!)
    ckpt2 = {
        "case_id": contract["case_id"], "status": "partial", "stage": "checkpoint_2_stage1_indexed",
        "generated_at": utc_now_iso(),
        "summary": {
            "total_files_discovered": len(corpus["records"]),
            "total_chunks_indexed": len(corpus["chunks"]),
            "logical_documents": len(corpus["lineage"]["documents"]),
            "questions_discovered": len(retrievals),
            "exceptions_count": len(corpus["exceptions"]),
        },
        "answers": [],
        "artifacts": {
            "corpus_inventory": "corpus_inventory.json", "metadata_catalog_csv": "metadata_catalog.csv",
            "directory_tree": "directory_tree.txt", "sha256sums": "SHA256SUMS.txt",
            "version_lineage": "version_lineage.json", "evidence_index": "evidence_index.json",
            "retrieval_candidates": "retrieval_candidates.json", "retrieval_trace": "retrieval_trace.jsonl",
            "exceptions_and_recovery": "exceptions_and_recovery.json", "operation_log": "operation_log.jsonl",
            "replay_verifier": "replay_qa.py",
        },
        "sources": [r["rel_path"] for r in corpus["records"]],
        "uncertainty": [{"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]} for ex in corpus["exceptions"]],
        "change_records": [{"event": "index_built", "files": len(corpus["records"]), "evidence_units": len(corpus["chunks"])}],
    }
    write_json_atomic(output_dir / "result.json", ckpt2)
    append_jsonl(op_log, {"event": "kb_checkpoint_2_complete", "files": len(corpus["records"]), "chunks": len(corpus["chunks"]), "questions": len(retrievals)})

    return {
        "case_id": contract["case_id"],
        "files_discovered": len(corpus["records"]),
        "evidence_units": len(corpus["chunks"]),
        "questions_discovered": len(retrievals),
        "exceptions_detected": len(corpus["exceptions"]),
        "next_action": f"Read {work_dir / 'qa_dossier.md'}, write {work_dir / 'grounded_answers.json'} citing evidence_id, then run verify_and_finalize_qa.py",
    }


def run_adhoc_query(output_dir: pathlib.Path, query: str) -> Dict[str, Any]:
    idx_doc = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    inv_doc = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    lin_doc = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    ret = HybridFivePoolRetriever(idx_doc["chunks"], inv_doc["files"], lin_doc).search(query)
    append_jsonl(output_dir / "retrieval_trace.jsonl", {
        "event": "adhoc_query", "query": query, "alerts": ret["alerts"],
        "top_current": [{"evidence_id": h["evidence_id"], "rel_path": h["rel_path"], "locator": h["locator"], "score": h["score"]} for h in ret["current_evidence"][:4]],
    })
    return ret


def run_read_doc(output_dir: pathlib.Path, target: str, page: Optional[int] = None, offset: int = 0, max_chars: int = 4000, limit: int = 20, char_offset: Optional[int] = None) -> Dict[str, Any]:
    idx_doc = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    chunks = idx_doc["chunks"]

    def _compact_chunk(c: Dict[str, Any], char_off: int = 0, char_lim: int = 4000) -> Dict[str, Any]:
        raw_t = c.get("raw_text") or ""
        sl = raw_t[char_off : char_off + char_lim]
        return {
            "evidence_id": c.get("evidence_id"),
            "file_id": c.get("file_id"),
            "rel_path": c.get("rel_path"),
            "version_label": c.get("version_label"),
            "version_status": c.get("version_status"),
            "locator": c.get("locator"),
            "page": c.get("page"),
            "paragraph_index": c.get("paragraph_index"),
            "line_range": c.get("line_range"),
            "sheet_name": c.get("sheet_name"),
            "row_number": c.get("row_number"),
            "cell_range": c.get("cell_range"),
            "ocr_derived": c.get("ocr_derived", False),
            "offset": char_off,
            "total_chars": len(raw_t),
            "has_more": (char_off + char_lim) < len(raw_t),
            "raw_text": sl,
        }

    if target.startswith("E") and target[1:].isdigit():
        c = next((x for x in chunks if x["evidence_id"] == target), None)
        eff_off = char_offset if char_offset is not None else offset
        return _compact_chunk(c, eff_off, max_chars) if c else {"error": f"evidence_id {target} not found"}
    matched = [x for x in chunks if x["file_id"] == target or x["rel_path"] == target]
    if page is not None:
        matched = [x for x in matched if x.get("page") == page]
    # Support character-level pagination cleanly on file targets too (fixes --read-doc D0001 --offset 6000 returning []!)
    if char_offset is not None or (offset > 0 and offset >= len(matched) and matched):
        eff_char_off = char_offset if char_offset is not None else offset
        full_joined = "\n\n".join(f"[{c.get('evidence_id')} | {c.get('locator')}]\n{c.get('raw_text') or ''}" for c in matched)
        return {
            "target": target,
            "page": page,
            "char_offset": eff_char_off,
            "total_chars": len(full_joined),
            "has_more": (eff_char_off + max_chars) < len(full_joined),
            "text_slice": full_joined[eff_char_off : eff_char_off + max_chars],
        }
    sliced = matched[offset : offset + limit]
    return {
        "target": target,
        "page": page,
        "offset": offset,
        "limit": limit,
        "total_chunks": len(matched),
        "has_more": (offset + limit) < len(matched),
        "chunks": [_compact_chunk(c, 0, max_chars) for c in sliced],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Research KB Grounded QA v3.0 — Stage 1 indexer & 5-pool retriever")
    ap.add_argument("--input", help="Input directory")
    ap.add_argument("--work", help="Working directory")
    ap.add_argument("--output", required=True, help="Output directory")
    ap.add_argument("--query", default=None, help="Run ad-hoc alias-forwarding 5-pool search")
    ap.add_argument("--read-doc", default=None, help="Read exact chunks by file_id, rel_path, or evidence_id (e.g. E0012)")
    ap.add_argument("--page", type=int, default=None, help="Optional page filter with --read-doc")
    ap.add_argument("--offset", type=int, default=0, help="Character offset (for E#### or large offsets) or chunk offset (for file) with --read-doc")
    ap.add_argument("--char-offset", type=int, default=None, help="Explicit character offset for --read-doc")
    ap.add_argument("--limit", type=int, default=20, help="Max chunks returned for file-level --read-doc")
    ap.add_argument("--max-chars", type=int, default=4000, help="Max raw_text characters per chunk or text slice")
    args = ap.parse_args()

    out_dir = pathlib.Path(args.output)
    if args.query:
        print(json.dumps(run_adhoc_query(out_dir, args.query), ensure_ascii=False, indent=2))
        return 0
    if args.read_doc:
        print(json.dumps(run_read_doc(out_dir, args.read_doc, page=args.page, offset=args.offset, max_chars=args.max_chars, limit=args.limit, char_offset=args.char_offset), ensure_ascii=False, indent=2))
        return 0
    if not args.input or not args.work:
        ap.error("--input and --work are required unless --query or --read-doc is specified.")

    summary = run_stage1(pathlib.Path(args.input), pathlib.Path(args.work), out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
