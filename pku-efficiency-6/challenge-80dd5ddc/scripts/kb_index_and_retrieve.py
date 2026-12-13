#!/usr/bin/env python3
"""Stage-1 library audit, version-aware indexing & multi-signal retriever for challenge-80dd5ddc.

Builds a deduplicated, version-tagged, coordinate-preserving evidence index over
a research document library, retrieves candidate evidence across canonical,
superseded, conflict, and admin-note pools with BM25 + exact-anchor matching,
flags version conflicts / access blocks / low-evidence abstention candidates,
saves early honest result.json, and generates /app/work/qa_dossier.md.

Also supports targeted ad-hoc queries via `--query "..."` against an existing index.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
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
    ADMIN_NOTE_NAME_RE,
    DATE_ISO_RE,
    DOI_RE,
    VERSION_TOKEN_RE,
    YEAR_RE,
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
    write_json,
)

CONTROL_FILENAMES = {"case.json", "task.md", "questions.json", "queries.json", "qa_questions.json"}
CONTROL_DIRS = {"environment", "__pycache__", ".git"}


# ---------------------------------------------------------------------------
# Phase 1: Inventory, Dedup & Four-Signal Version Lineage
# ---------------------------------------------------------------------------

def _normalize_stem(filename: str) -> str:
    stem = pathlib.PurePosixPath(filename).stem.lower()
    stem = re.sub(r"[\s_\-.]*(?:v|ver|version|rev|revision|r)\s*\d+(?:\.\d+)*", "", stem)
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


def audit_and_index_corpus(input_dir: pathlib.Path, op_log: pathlib.Path) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    empty_dirs: List[str] = []
    visited_real: Set[str] = set()
    fcount = 0

    def add_exc(code: str, path_str: str, reason: str, severity: str = "warning", recovery: str = "", file_id: Optional[str] = None) -> None:
        item = {
            "error_code": code,
            "file_id": file_id,
            "path": path_str,
            "severity": severity,
            "reason": reason,
            "recovery_action": recovery,
            "recorded_at": utc_now_iso(),
        }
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
            entries = sorted(os.listdir(cur))
        except PermissionError as exc:
            add_exc("ERR_PERMISSION_DENIED", rel_prefix or ".", f"Directory unreadable: {exc}", "error", f"Grant read+execute permission on '{rel_prefix or '.'}'.")
            return
        except OSError as exc:
            add_exc("ERR_IO_READ", rel_prefix or ".", str(exc), "error", "Check filesystem permissions.")
            return

        if not entries and rel_prefix:
            empty_dirs.append(rel_prefix)
            add_exc("ERR_EMPTY_DIR", rel_prefix, "Empty directory contains no files.", "info", "Verify whether missing materials should reside here.")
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
            mode_oct = oct(stat.S_IMODE(lst.st_mode))
            is_link = stat.S_ISLNK(lst.st_mode)
            target = os.readlink(full) if is_link else None

            if is_link and not full.exists():
                fcount += 1
                fid = f"D{fcount:04d}"
                records.append({
                    "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                    "is_symlink": True, "symlink_target": target, "permissions_octal": mode_oct,
                    "readable": False, "size_bytes": 0, "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                    "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "broken_symlink", "is_corrupt": True, "is_empty": False, "extension_mismatch": False},
                    "extraction_status": "broken_symlink",
                })
                add_exc("ERR_BROKEN_SYMLINK", rel, f"Target missing: {target}", "error", f"Restore '{target}'.", fid)
                continue

            if full.is_dir():
                walk(full, rel)
                continue
            if not full.is_file():
                continue

            fcount += 1
            fid = f"D{fcount:04d}"
            st = full.stat()
            mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")
            digest, herr = sha256_file(full)
            if herr is not None:
                records.append({
                    "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                    "is_symlink": is_link, "symlink_target": target, "permissions_octal": mode_oct,
                    "readable": False, "size_bytes": st.st_size, "mtime_iso": mtime_iso,
                    "sha256": None, "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "is_corrupt": False, "is_empty": False, "extension_mismatch": False},
                    "extraction_status": "permission_denied",
                })
                add_exc("ERR_PERMISSION_DENIED" if "PermissionError" in herr else "ERR_IO_READ", rel, herr, "error", f"Grant read permission (chmod u+r) on '{rel}'.", fid)
                continue

            sniff = sniff_file_type(full)
            records.append({
                "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                "is_symlink": is_link, "symlink_target": target, "permissions_octal": mode_oct,
                "readable": True, "size_bytes": st.st_size, "mtime_iso": mtime_iso,
                "sha256": digest, "sniff": sniff, "extraction_status": "pending",
            })
            if sniff.get("is_empty"):
                add_exc("ERR_EMPTY_FILE", rel, "Zero-byte file.", "warning", "Replace from source if unintended.", fid)
            if sniff.get("extension_mismatch"):
                add_exc("ERR_EXTENSION_MISMATCH", rel, f"Extension {sniff['extension']} mismatches detected kind {sniff['detected_kind']}.", "warning", "Verify file format.", fid)
            if sniff.get("is_corrupt"):
                add_exc("ERR_CORRUPT_FILE", rel, str(sniff.get("corrupt_reason")), "error", "Provide intact file copy.", fid)

    walk(input_dir)
    if not records:
        add_exc("ERR_EMPTY_INPUT_CORPUS", ".", "Input directory contains zero discoverable files.", "error", "Verify input mount path and directory permissions.")

    # Extract coordinate chunks & metadata
    all_chunks: List[Dict[str, Any]] = []
    texts: Dict[str, str] = {}
    doc_meta: Dict[str, Dict[str, Any]] = {}
    for r in records:
        fid = r["file_id"]
        if not r["readable"]:
            texts[fid] = ""
            doc_meta[fid] = {"title": None, "internal_version": None, "document_date": None, "doi": None, "is_admin_note": False}
            continue
        ext = extract_coordinate_chunks(pathlib.Path(r["abs_path"]), r["sniff"], fid, r["rel_path"])
        texts[fid] = ext.get("full_text") or ""
        r["extraction_method"] = ext.get("method")
        r["extraction_warnings"] = ext.get("warnings") or []
        r["chunk_count"] = len(ext.get("chunks") or [])
        if ext.get("error"):
            r["extraction_status"] = "failed"
            add_exc("ERR_EXTRACTION_FAILED", r["rel_path"], str(ext["error"]), "error", "Check file corruption/encryption.", fid)
        elif any(w.startswith("scanned_or_low_text_pages:") for w in r["extraction_warnings"]):
            r["extraction_status"] = "partial_scanned_no_text" if r["chunk_count"] > 0 else "scanned_no_text"
            add_exc("ERR_SCANNED_NO_TEXT", r["rel_path"], f"Low/no text layer ({r['extraction_warnings']}).", "warning", "Run OCR (pdftoppm + tesseract) to recover text.", fid)
        else:
            r["extraction_status"] = "indexed" if r["chunk_count"] > 0 else "no_text"

        # Extract basic grounding metadata from actual content
        txt = texts[fid]
        emb = ext.get("embedded_meta") or {}
        title = emb.get("title")
        if not title and txt.strip():
            m_h1 = re.search(r"(?:^|\n)\s*#\s+(.{3,220})", txt[:2000])
            m_kv = re.search(r"(?:^|\n)\s*(?:Title|标题)\s*[:：]\s*(.{3,220})", txt[:2000], re.IGNORECASE)
            if m_kv:
                title = m_kv.group(1).strip()
            elif m_h1:
                title = m_h1.group(1).strip()
            else:
                first_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                if first_lines:
                    title = first_lines[0][:180]
        m_ver = re.search(r"(?:^|\n)\s*(?:Version|Rev(?:ision)?|版本|修订版)\s*[:：]?\s*([Vv]?\d+(?:\.\d+)*(?:[-_A-Za-z0-9\u4e00-\u9fff]{0,16})?)", txt[:3000], re.IGNORECASE)
        m_date = DATE_ISO_RE.search(txt[:3000])
        m_doi = DOI_RE.search(txt[:8000])
        dir_hits = len(ADMIN_DIRECTIVE_RE.findall(txt[:5000]))
        strong_name = bool(re.search(r"(admin|changelog|version[_ -]?note|errata|workorder|manifest|handover|版本说明|变更记录)", r["filename"], re.IGNORECASE))
        is_admin = bool(
            r["sniff"]["detected_kind"] in ("markdown", "text", "json", "yaml")
            and (dir_hits >= 2 or (strong_name and dir_hits >= 1))
        )
        doc_meta[fid] = {
            "title": title,
            "internal_version": m_ver.group(1).strip() if m_ver else None,
            "document_date": m_date.group(1) if m_date else None,
            "doi": m_doi.group(1).rstrip(".,;)") if m_doi else None,
            "is_admin_note": is_admin,
        }
        r["metadata"] = doc_meta[fid]
        all_chunks.extend(ext.get("chunks") or [])

    # Build dedup + 4-signal version lineage
    lineage = _build_version_lineage(records, texts, doc_meta)

    # Enrich records & chunks with version metadata
    by_id = {r["file_id"]: r for r in records}
    for r in records:
        vi = lineage["file_version_info"][r["file_id"]]
        r["family_id"] = vi["family_id"]
        r["version_status"] = vi["version_status"]
        r["canonical_file_id"] = vi["canonical_file_id"]
        r["superseded_by"] = vi["superseded_by"]
        r["version_label"] = doc_meta[r["file_id"]].get("internal_version") or _infer_version_label(r["filename"], vi["version_status"])

    for ch in all_chunks:
        r = by_id[ch["file_id"]]
        ch["sha256_prefix"] = (r["sha256"] or "")[:12]
        ch["family_id"] = r["family_id"]
        ch["version_status"] = r["version_status"]
        ch["version_label"] = r["version_label"]
        ch["superseded_by"] = r["superseded_by"]
        ch["is_admin_note"] = r["metadata"]["is_admin_note"]

    return {
        "records": records,
        "chunks": all_chunks,
        "texts": texts,
        "lineage": lineage,
        "exceptions": exceptions,
        "empty_dirs": empty_dirs,
    }


def _infer_version_label(filename: str, vstatus: str) -> str:
    m = VERSION_TOKEN_RE.search(filename)
    if m:
        num = m.group(1) or m.group(2)
        return f"v{num}"
    return vstatus


def _build_version_lineage(records: List[Dict[str, Any]], texts: Dict[str, str], doc_meta: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    by_id = {r["file_id"]: r for r in records}
    # Scan admin directives
    all_names = {r["filename"]: r["file_id"] for r in records}
    all_rels = {r["rel_path"]: r["file_id"] for r in records}
    cands = sorted(set(list(all_names.keys()) + list(all_rels.keys())), key=len, reverse=True)
    directives: List[Dict[str, Any]] = []
    for r in records:
        fid = r["file_id"]
        if not r["readable"] or not doc_meta[fid]["is_admin_note"]:
            continue
        for lno, ln in enumerate(texts.get(fid, "").splitlines(), 1):
            s = ln.strip()
            if not s or not ADMIN_DIRECTIVE_RE.search(s):
                continue
            mentions: List[Tuple[int, str, str]] = []
            spans: List[Tuple[int, int]] = []
            for c in cands:
                if len(c) < 4:
                    continue
                pos = s.find(c)
                if pos != -1:
                    sp = (pos, pos + len(c))
                    if not any(not (sp[1] <= u[0] or sp[0] >= u[1]) for u in spans):
                        spans.append(sp)
                        tf = all_rels.get(c) or all_names.get(c)
                        if tf and tf != fid:
                            mentions.append((pos, c, tf))
            mentions.sort(key=lambda x: x[0])
            if not mentions:
                continue
            low = s.lower()
            rel = "note_mention"
            pair = None
            if len(mentions) >= 2:
                f1, f2 = mentions[0][2], mentions[1][2]
                if re.search(r"(superseded\s+by|replaced\s+by|被.*?(?:替代|取代|覆盖))", low):
                    rel, pair = "supersedes", [f2, f1]
                elif re.search(r"(supersede[sd]?|replace[sd]?|替代|取代|覆盖)", low):
                    rel, pair = "supersedes", [f1, f2]
                elif re.search(r"(alias|same\s+as|renamed\s+from|duplicate\s+of|别名|副本|改名自)", low):
                    rel, pair = "alias_of", [f1, f2]
            elif len(mentions) == 1:
                f1 = mentions[0][2]
                if re.search(r"(obsolete|deprecated|retracted|作废|废弃|淘汰|停用)", low):
                    rel, pair = "mark_obsolete", [f1, f1]
                elif re.search(r"(canonical|authoritative|current|现行|权威|正式定稿)", low):
                    rel, pair = "mark_canonical", [f1, f1]
            directives.append({
                "source_file": r["rel_path"],
                "line_no": lno,
                "excerpt": s[:300],
                "relation": rel,
                "ordered_pair": pair,
                "mentioned_files": [{"name": m[1], "file_id": m[2]} for m in mentions],
            })

    # Exact SHA-256 duplicates
    sha_groups: Dict[str, List[str]] = defaultdict(list)
    norm_hash: Dict[str, Optional[str]] = {}
    tok_sets: Dict[str, Set[str]] = {}
    for r in records:
        fid = r["file_id"]
        if r["readable"] and r["sha256"] and not r["sniff"].get("is_corrupt") and not r["sniff"].get("is_empty"):
            sha_groups[r["sha256"]].append(fid)
        ni = normalize_for_identity(texts.get(fid, ""))
        norm_hash[fid] = sha256_text(ni) if len(ni) >= 40 else None
        tok_sets[fid] = set(tokenize_search(texts.get(fid, "")[:16000]))

    def _prio(fid: str) -> Tuple[int, int, str]:
        low = by_id[fid]["rel_path"].lower()
        pen = 2 if any(k in low for k in ("backup", "copy", "old", "dup", "副本", "备份", "(1)")) else 0
        return (pen, len(by_id[fid]["rel_path"]), by_id[fid]["rel_path"])

    exact_dup_of: Dict[str, str] = {}
    exact_groups: List[Dict[str, Any]] = []
    for digest, fids in sorted(sha_groups.items()):
        if len(fids) > 1:
            ordered = sorted(fids, key=_prio)
            for d in ordered[1:]:
                exact_dup_of[d] = ordered[0]
            exact_groups.append({"sha256": digest, "canonical": ordered[0], "duplicates": ordered[1:], "paths": [by_id[x]["rel_path"] for x in ordered]})

    # Normalized text aliases
    nh_groups: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fid = r["file_id"]
        if fid not in exact_dup_of and norm_hash.get(fid):
            nh_groups[norm_hash[fid]].append(fid)
    content_alias_of: Dict[str, str] = {}
    for nh, fids in sorted(nh_groups.items()):
        if len(fids) > 1:
            ordered = sorted(fids, key=_prio)
            for a in ordered[1:]:
                content_alias_of[a] = ordered[0]

    # Union-Find families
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
    for a, p in content_alias_of.items():
        union(a, p)
    for dir_it in directives:
        if dir_it["relation"] in ("supersedes", "alias_of") and dir_it["ordered_pair"]:
            a, b = dir_it["ordered_pair"]
            if a in by_id and b in by_id:
                union(a, b)

    eligible = [r["file_id"] for r in records if r["readable"] and not r["sniff"].get("is_corrupt") and not r["sniff"].get("is_empty") and not doc_meta[r["file_id"]]["is_admin_note"]]
    for i in range(len(eligible)):
        for j in range(i + 1, len(eligible)):
            fa, fb = eligible[i], eligible[j]
            if find(fa) == find(fb):
                continue
            if doc_meta[fa]["doi"] and doc_meta[fb]["doi"] and doc_meta[fa]["doi"].lower() == doc_meta[fb]["doi"].lower():
                union(fa, fb)
                continue
            ta, tb = normalize_for_identity(doc_meta[fa]["title"] or ""), normalize_for_identity(doc_meta[fb]["title"] or "")
            if len(ta) >= 12 and ta == tb:
                union(fa, fb)
                continue
            sa, sb = tok_sets[fa], tok_sets[fb]
            jacc = len(sa & sb) / len(sa | sb) if (sa and sb) else 0.0
            if jacc >= 0.42:
                union(fa, fb)
                continue
            st_a, st_b = _normalize_stem(by_id[fa]["filename"]), _normalize_stem(by_id[fb]["filename"])
            if len(st_a) >= 4 and st_a == st_b and jacc >= 0.18:
                union(fa, fb)

    fam_map: Dict[str, List[str]] = defaultdict(list)
    for r in records:
        fam_map[find(r["file_id"])].append(r["file_id"])

    admin_sup = [(d["ordered_pair"][0], d["ordered_pair"][1], d) for d in directives if d["relation"] == "supersedes" and d["ordered_pair"]]
    admin_obs = {d["ordered_pair"][0] for d in directives if d["relation"] == "mark_obsolete" and d["ordered_pair"]}
    admin_can = {d["ordered_pair"][0] for d in directives if d["relation"] == "mark_canonical" and d["ordered_pair"]}

    families: List[Dict[str, Any]] = []
    file_vinfo: Dict[str, Dict[str, Any]] = {}
    warnings: List[Dict[str, Any]] = []

    for idx, root in enumerate(sorted(fam_map.keys()), 1):
        fam_id = f"FAM-{idx:03d}"
        members = sorted(fam_map[root])
        substantive = [m for m in members if m not in exact_dup_of and m not in content_alias_of]
        edges: List[Dict[str, Any]] = []
        for m in members:
            if m in exact_dup_of:
                edges.append({"from_id": exact_dup_of[m], "to_id": m, "relation": "exact_duplicate_of", "signals": ["sha256"]})
            elif m in content_alias_of:
                edges.append({"from_id": content_alias_of[m], "to_id": m, "relation": "content_alias_of", "signals": ["normalized_text_sha256"]})

        scores: Dict[str, Dict[str, Any]] = {}
        for m in substantive:
            r = by_id[m]
            p1 = (10 if m in admin_can else 0) - (10 if m in admin_obs else 0)
            for nw, ol, _ in admin_sup:
                if nw == m and ol in members:
                    p1 += 8
                if ol == m and nw in members:
                    p1 -= 8
            is_draft = bool(re.search(r"(draft|preliminary|wip|草稿|初稿)", (texts.get(m, "")[:1200] + " " + r["filename"]), re.IGNORECASE))
            scores[m] = {
                "p1": p1,
                "p2_ver": _parse_ver_tuple(doc_meta[m]["internal_version"]) or (0,),
                "p2_date": doc_meta[m]["document_date"] or "",
                "p2_draft": is_draft,
                "p4_ver": _parse_ver_tuple(r["filename"]) or (0,),
                "p4_final": bool(re.search(r"(final|latest|定稿|最新)", r["filename"].lower())),
                "p4_mtime": r["mtime_iso"],
            }

        ranked = sorted(
            substantive,
            key=lambda fid: (scores[fid]["p1"], 0 if scores[fid]["p2_draft"] else 1, scores[fid]["p2_ver"], scores[fid]["p2_date"], scores[fid]["p4_ver"], scores[fid]["p4_mtime"]),
            reverse=True,
        )
        canonical_id = ranked[0] if ranked else members[0]
        fork_conflict = False

        if len(ranked) >= 2:
            top, sec = ranked[0], ranked[1]
            if (scores[sec]["p4_final"] and not scores[top]["p4_final"]) or (scores[sec]["p4_ver"] > scores[top]["p4_ver"]):
                warnings.append({
                    "warning_code": "WARN_FILENAME_CONTRADICTS_CONTENT",
                    "family_id": fam_id,
                    "canonical_file": by_id[top]["rel_path"],
                    "misleading_file": by_id[sec]["rel_path"],
                })
            if (
                scores[top]["p1"] == scores[sec]["p1"] == 0
                and scores[top]["p2_ver"] == scores[sec]["p2_ver"]
                and scores[top]["p2_date"] == scores[sec]["p2_date"]
                and scores[top]["p2_draft"] == scores[sec]["p2_draft"]
                and scores[top]["p4_ver"] == scores[sec]["p4_ver"]
            ):
                fork_conflict = True
                edges.append({"from_id": top, "to_id": sec, "relation": "fork_conflict_with", "signals": ["no_authoritative_tiebreaker"]})
            else:
                for k in range(len(ranked) - 1):
                    nw, ol = ranked[k], ranked[k + 1]
                    sigs = [f"P1_admin:{d['source_file']}#L{d['line_no']}" for an, ao, d in admin_sup if an == nw and ao == ol]
                    if scores[nw]["p2_ver"] != scores[ol]["p2_ver"]:
                        sigs.append("P2_internal_version")
                    if scores[nw]["p2_date"] != scores[ol]["p2_date"]:
                        sigs.append("P2_internal_date")
                    if not sigs:
                        sigs.append("P4_filename_or_mtime")
                    edges.append({"from_id": nw, "to_id": ol, "relation": "supersedes", "signals": sigs})

        for m in members:
            r = by_id[m]
            if not r["readable"] or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
                vs, sb = "unreadable_or_corrupt", None
            elif m in exact_dup_of:
                vs, sb = "exact_duplicate_alias", exact_dup_of[m]
            elif m in content_alias_of:
                vs, sb = "content_equivalent_alias", content_alias_of[m]
            elif fork_conflict and m in ranked[:2]:
                vs, sb = "fork_conflict", None
            elif m == canonical_id:
                vs, sb = "canonical_current", None
            elif scores.get(m, {}).get("p2_draft"):
                vs, sb = "draft_or_preprint", canonical_id
            else:
                vs = "superseded"
                sb = next((e["from_id"] for e in edges if e["relation"] == "supersedes" and e["to_id"] == m), canonical_id)
            file_vinfo[m] = {"family_id": fam_id, "version_status": vs, "canonical_file_id": canonical_id, "superseded_by": sb}

        families.append({
            "family_id": fam_id,
            "canonical_file_id": canonical_id,
            "canonical_path": by_id[canonical_id]["rel_path"],
            "member_count": len(members),
            "fork_conflict": fork_conflict,
            "members": [{"file_id": m, "rel_path": by_id[m]["rel_path"], "version_status": file_vinfo[m]["version_status"], "superseded_by": file_vinfo[m]["superseded_by"], "sha256_prefix": (by_id[m]["sha256"] or "")[:12]} for m in members],
            "edges": edges,
        })

    return {
        "families": families,
        "file_version_info": file_vinfo,
        "exact_duplicate_groups": exact_groups,
        "admin_directives": directives,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Phase 2: Offline Multi-Signal Hybrid Version-Aware Retriever
# ---------------------------------------------------------------------------

def _load_retrieval_config() -> Dict[str, Any]:
    cfg_path = SCRIPT_DIR.parent / "templates" / "retrieval_config.json"
    if cfg_path.is_file():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


class HybridVersionRetriever:
    """Okapi BM25 + exact technical anchor + filename/alias + dual-pool version-aware ranker."""

    def __init__(self, chunks: List[Dict[str, Any]], records: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None):
        cfg = config or _load_retrieval_config()
        bm25_cfg = cfg.get("bm25") or {}
        weights = cfg.get("scoring_weights") or {}
        abst = cfg.get("abstention_thresholds") or {}
        self.chunks = chunks
        self.records = records
        self.k1 = float(bm25_cfg.get("k1", 1.5))
        self.b = float(bm25_cfg.get("b", 0.75))
        self.anchor_weight = float(weights.get("exact_technical_anchor_bonus", 2.5))
        self.path_weight = float(weights.get("path_and_alias_overlap_bonus", 0.8))
        self.cov_weight = float(weights.get("query_term_coverage_bonus", 1.2))
        self.min_score = float(abst.get("min_top_canonical_score", 2.0))
        self.min_cov = float(abst.get("min_term_coverage_without_anchors", 0.25))
        self.doc_tokens: List[Counter] = []
        self.doc_lens: List[int] = []
        self.doc_anchors: List[Set[str]] = []
        self.df: Counter = Counter()

        for ch in chunks:
            toks = tokenize_search(f"{ch['rel_path']} {ch.get('section') or ''} {ch['text']}")
            c = Counter(toks)
            self.doc_tokens.append(c)
            self.doc_lens.append(len(toks))
            self.doc_anchors.append(set(extract_technical_signals(ch["text"])))
            for t in c.keys():
                self.df[t] += 1

        self.N = len(chunks)
        self.avgdl = (sum(self.doc_lens) / self.N) if self.N else 1.0

    def search(self, query: str, top_k_canonical: int = 8, top_k_historical: int = 4) -> Dict[str, Any]:
        q_toks = tokenize_search(query)
        q_set = set(q_toks)
        q_anchors = set(extract_technical_signals(query))

        scored: List[Tuple[float, Dict[str, Any], Dict[str, Any]]] = []
        for idx, ch in enumerate(self.chunks):
            # Exclude exact byte duplicate copies from redundant scoring (keep canonical copy)
            if ch.get("version_status") == "exact_duplicate_alias":
                continue
            tf_map = self.doc_tokens[idx]
            dl = self.doc_lens[idx]
            bm25 = 0.0
            matched_terms: List[str] = []
            for qt in q_set:
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                matched_terms.append(qt)
                df = self.df.get(qt, 0)
                idf = math.log(1.0 + (self.N - df + 0.5) / (df + 0.5))
                bm25 += idf * (tf * (self.k1 + 1.0)) / (tf + self.k1 * (1.0 - self.b + self.b * dl / self.avgdl))

            # Exact technical anchor bonus (DOIs, IDs, numbers+units)
            anchor_hits = sorted(q_anchors & self.doc_anchors[idx])
            anchor_bonus = self.anchor_weight * len(anchor_hits)

            # Filename / path mention bonus
            path_toks = set(tokenize_search(ch["rel_path"]))
            path_overlap = len(q_set & path_toks)
            path_bonus = self.path_weight * path_overlap

            # Coverage fraction bonus
            coverage = len(matched_terms) / max(1, len(q_set))
            total_score = bm25 + anchor_bonus + path_bonus + self.cov_weight * coverage

            if total_score > 0.05:
                scored.append((
                    round(total_score, 4),
                    ch,
                    {
                        "bm25": round(bm25, 4),
                        "anchor_hits": anchor_hits,
                        "term_coverage": round(coverage, 3),
                        "matched_terms": sorted(matched_terms)[:15],
                    },
                ))

        scored.sort(key=lambda x: x[0], reverse=True)

        canonical_hits: List[Dict[str, Any]] = []
        historical_hits: List[Dict[str, Any]] = []
        admin_hits: List[Dict[str, Any]] = []

        for sc, ch, breakdown in scored:
            entry = {
                "score": sc,
                "breakdown": breakdown,
                "chunk_id": ch["chunk_id"],
                "file_id": ch["file_id"],
                "rel_path": ch["rel_path"],
                "sha256_prefix": ch["sha256_prefix"],
                "family_id": ch["family_id"],
                "version_label": ch["version_label"],
                "version_status": ch["version_status"],
                "superseded_by": ch["superseded_by"],
                "page": ch["page"],
                "section": ch["section"],
                "paragraph_index": ch["paragraph_index"],
                "line_range": ch["line_range"],
                "locator": ch["locator"],
                "ocr_derived": ch["ocr_derived"],
                "text": ch["text"],
            }
            if ch.get("is_admin_note"):
                if len(admin_hits) < 3:
                    admin_hits.append(entry)
            elif ch.get("version_status") in ("canonical_current", "fork_conflict"):
                if len(canonical_hits) < top_k_canonical:
                    canonical_hits.append(entry)
            else:
                if len(historical_hits) < top_k_historical:
                    historical_hits.append(entry)

        # Check access/format blocks: does query reference an unreadable/corrupt/scanned file?
        blocked_alerts: List[Dict[str, Any]] = []
        for r in self.records:
            if not r["readable"] or r["sniff"].get("is_corrupt") or r["extraction_status"] in ("scanned_no_text", "failed", "permission_denied", "broken_symlink"):
                rtoks = set(tokenize_search(r["rel_path"] + " " + (r.get("metadata", {}).get("title") or "")))
                overlap = sorted(q_set & rtoks)
                if overlap:
                    blocked_alerts.append({
                        "file_id": r["file_id"],
                        "rel_path": r["rel_path"],
                        "extraction_status": r["extraction_status"],
                        "matched_query_terms": overlap,
                        "permissions_octal": r["permissions_octal"],
                    })

        # Check version-conflict / supersession alert
        can_fams = {h["family_id"] for h in canonical_hits[:4]}
        hist_fams = {h["family_id"] for h in historical_hits[:4]}
        version_conflict_families = sorted(can_fams & hist_fams)
        fork_families = sorted({h["family_id"] for h in canonical_hits if h["version_status"] == "fork_conflict"})

        max_score = canonical_hits[0]["score"] if canonical_hits else (admin_hits[0]["score"] if admin_hits else 0.0)
        max_cov = max([h["breakdown"]["term_coverage"] for h in (canonical_hits[:3] + admin_hits[:2])], default=0.0)
        top_anchors = sum(len(h["breakdown"]["anchor_hits"]) for h in canonical_hits[:2])
        low_evidence_alert = (max_score < self.min_score) or (max_cov < self.min_cov and top_anchors == 0)

        return {
            "query": query,
            "query_tokens": sorted(q_set),
            "query_anchors": sorted(q_anchors),
            "canonical_hits": canonical_hits,
            "historical_or_superseded_hits": historical_hits,
            "admin_note_hits": admin_hits,
            "alerts": {
                "access_or_format_blocked": blocked_alerts,
                "version_supersession_overlap_families": version_conflict_families,
                "fork_conflict_families": fork_families,
                "low_evidence_abstention_candidate": low_evidence_alert,
                "top_canonical_score": max_score,
                "top_term_coverage": max_cov,
            },
        }


# ---------------------------------------------------------------------------
# Dossier & Early Result Builder
# ---------------------------------------------------------------------------

def build_qa_dossier(
    contract: Dict[str, Any],
    corpus: Dict[str, Any],
    retrievals: List[Dict[str, Any]],
) -> str:
    lines: List[str] = []
    lines.append(f"# Grounded QA Evidence Dossier — `{contract['case_id']}`\n")
    lines.append("## 1. Case Contract & Corpus Health")
    lines.append(f"- `case_id`: `{contract['case_id']}`")
    lines.append(f"- `output_contract_fields`: `{json.dumps(contract['output_contract_fields'], ensure_ascii=False)}`")
    lines.append(f"- Total files discovered: **{len(corpus['records'])}** | Indexed chunks: **{len(corpus['chunks'])}** | Questions discovered: **{len(contract['questions'])}**")

    unreadable_or_bad = [r for r in corpus["records"] if not r["readable"] or r["sniff"].get("is_corrupt") or r["extraction_status"] in ("scanned_no_text", "partial_scanned_no_text", "failed")]
    if unreadable_or_bad:
        lines.append("\n### Unreadable / Corrupt / Low-Text Files (DO NOT FABRICATE CONTENT FROM THESE!)")
        for r in unreadable_or_bad:
            lines.append(f"- `{r['file_id']}` `{r['rel_path']}` | status=`{r['extraction_status']}` | perm=`{r['permissions_octal']}` | warnings=`{r.get('extraction_warnings')}`")

    # Admin version notes verbatim
    admin_recs = [r for r in corpus["records"] if r["readable"] and r.get("metadata", {}).get("is_admin_note")]
    if admin_recs:
        lines.append("\n## 2. Administrative Version Notes & Directives (AUTHORITATIVE)")
        for ar in admin_recs:
            lines.append(f"### `{ar['rel_path']}` (`{ar['file_id']}`)")
            lines.append("```text")
            lines.append((corpus["texts"].get(ar["file_id"], "") or "").strip()[:2800])
            lines.append("```")

    # Multi-file version families
    multi = [f for f in corpus["lineage"]["families"] if f["member_count"] > 1]
    if multi:
        lines.append("\n## 3. Multi-Version & Alias Families")
        for fam in multi:
            lines.append(f"- **{fam['family_id']}** (Canonical: `{fam['canonical_path']}`, fork_conflict={fam['fork_conflict']}):")
            for m in fam["members"]:
                lines.append(f"  - `{m['file_id']}` `{m['rel_path']}` -> `{m['version_status']}` (superseded_by={m['superseded_by']}, sha={m['sha256_prefix']})")

    # Per-question evidence packets
    lines.append("\n## 4. Question-by-Question Retrieved Evidence Packets")
    if not retrievals:
        lines.append("- No structured questions auto-detected in `case.json`/`task.md`. Read `/input/task.md` carefully and use `kb_index_and_retrieve.py --query \"...\"` for each question!")
    for item in retrievals:
        qid = item["question_id"]
        q = item["question"]
        ret = item["retrieval"]
        al = ret["alerts"]
        lines.append(f"\n### {qid}: {q}")
        lines.append(f"- **Alerts**: `low_evidence={al['low_evidence_abstention_candidate']}` (top_score={al['top_canonical_score']}, cov={al['top_term_coverage']}) | `version_overlap_families={al['version_supersession_overlap_families']}` | `fork_conflicts={al['fork_conflict_families']}` | `blocked_files={[b['rel_path'] for b in al['access_or_format_blocked']]}`")

        if ret["admin_note_hits"]:
            lines.append("- **Admin Note Hits**:")
            for h in ret["admin_note_hits"]:
                lines.append(f"  - `[{h['rel_path']} | {h['version_label']} | {h['locator']}]` (score={h['score']}, sha={h['sha256_prefix']}): `{h['text'].replace(chr(10), ' ')[:360]}`")

        lines.append("- **Canonical Current Hits**:")
        if not ret["canonical_hits"]:
            lines.append("  - *(None)*")
        for h in ret["canonical_hits"][:6]:
            lines.append(f"  - `[{h['rel_path']} | {h['version_label']} ({h['version_status']}) | {h['locator']}]` (score={h['score']}, sha={h['sha256_prefix']}, ocr={h['ocr_derived']}):")
            lines.append(f"    > {h['text'].replace(chr(10), ' ')[:450]}")

        if ret["historical_or_superseded_hits"]:
            lines.append("- **Superseded / Draft / Historical Hits (USE ONLY TO CONTRAST AGAINST CANONICAL — NEVER CITE AS CURRENT TRUTH WITHOUT FLAGGING!)**:")
            for h in ret["historical_or_superseded_hits"][:3]:
                lines.append(f"  - `[{h['rel_path']} | {h['version_label']} ({h['version_status']}, superseded_by={h['superseded_by']}) | {h['locator']}]` (score={h['score']}):")
                lines.append(f"    > {h['text'].replace(chr(10), ' ')[:360]}")

    lines.append("""
## 5. Required Output Schema for `/app/work/grounded_answers.json`
Write `/app/work/grounded_answers.json` with verified verbatim quotes copied directly from the chunks/source files above:
```json
{
  "answers": [
    {
      "question_id": "Q1",
      "question": "...",
      "support_status": "supported | partially_supported | conflicting_evidence | insufficient_or_absent | blocked_by_access_or_format",
      "answer_summary": "Concise grounded answer referencing exact document/version/paragraph coordinates.",
      "claims": [
        {
          "claim_id": "Q1-C1",
          "claim_text": "Single atomic factual claim.",
          "support_status": "supported",
          "citations": [
            {
              "file_path": "relative/path/in/input.pdf",
              "version_label": "v2.0",
              "citation_role": "primary_evidence | historical_comparison | conflict_side_a | conflict_side_b | admin_directive",
              "page": 2,
              "section": null,
              "paragraph_index": 1,
              "line_range": null,
              "locator": "page:2, paragraph:1",
              "verbatim_quote": "EXACT substring from that file/page/paragraph"
            }
          ]
        }
      ],
      "version_notes": "Explain any superseded version differences or why canonical version was selected.",
      "uncertainty_and_gaps": {
        "missing_evidence": null,
        "searched_scope": ["list of searched files/families"],
        "blocked_files": [],
        "recovery_action": null
      }
    }
  ],
  "contract_field_overrides": {},
  "additional_uncertainty": []
}
```
""")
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
    append_jsonl(op_log, {"event": "kb_stage1_start", "case_id": contract["case_id"], "tools": tools})
    append_jsonl(ret_trace, {"event": "retrieval_session_start", "case_id": contract["case_id"], "questions_discovered": len(contract["questions"]), "recorded_at": utc_now_iso()})

    corpus = audit_and_index_corpus(input_dir, op_log)
    retriever = HybridVersionRetriever(corpus["chunks"], corpus["records"])

    retrievals: List[Dict[str, Any]] = []
    for qobj in contract["questions"]:
        ret = retriever.search(qobj["question"])
        retrievals.append({"question_id": qobj["question_id"], "question": qobj["question"], "source": qobj["source"], "retrieval": ret})
        append_jsonl(ret_trace, {
            "event": "retrieve",
            "question_id": qobj["question_id"],
            "question": qobj["question"],
            "alerts": ret["alerts"],
            "top_canonical": [{"chunk_id": h["chunk_id"], "rel_path": h["rel_path"], "version_status": h["version_status"], "locator": h["locator"], "score": h["score"]} for h in ret["canonical_hits"][:5]],
            "top_historical": [{"chunk_id": h["chunk_id"], "rel_path": h["rel_path"], "version_status": h["version_status"], "locator": h["locator"], "score": h["score"]} for h in ret["historical_or_superseded_hits"][:3]],
        })

    # Write core index & audit artifacts
    inventory_doc = {
        "schema_version": "research-kb-grounded-qa/v1",
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools_detected": tools,
        "empty_directories": corpus["empty_dirs"],
        "total_discovered": len(corpus["records"]),
        "total_chunks_indexed": len(corpus["chunks"]),
        "files": [
            {k: v for k, v in r.items() if k != "abs_path"}
            for r in corpus["records"]
        ],
    }
    write_json(output_dir / "corpus_inventory.json", inventory_doc)

    # Write SHA256SUMS.txt, directory_tree.txt & metadata_catalog.csv for independent library auditability
    sha_lines = [f"{r['sha256']}  {r['rel_path']}" for r in corpus["records"] if r.get("readable") and r.get("sha256")]
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(sorted(sha_lines)) + ("\n" if sha_lines else ""), encoding="utf-8")

    tree_lines = ["corpus/"]
    for r in sorted(corpus["records"], key=lambda x: x["rel_path"]):
        tree_lines.append(f"  {r['rel_path']}  [{r['sniff'].get('detected_kind')} | perm={r['permissions_octal']} | {r['version_status']} | chunks={r.get('chunk_count', 0)}]")
    for ed in sorted(corpus["empty_dirs"]):
        tree_lines.append(f"  {ed}/  [EMPTY_DIR]")
    (output_dir / "directory_tree.txt").write_text("\n".join(tree_lines) + "\n", encoding="utf-8")

    with (output_dir / "metadata_catalog.csv").open("w", encoding="utf-8", newline="") as cf:
        cols = ["file_id", "rel_path", "detected_kind", "readable", "permissions_octal", "size_bytes", "sha256", "family_id", "version_label", "version_status", "superseded_by", "chunk_count", "title", "document_date", "doi"]
        w = csv.DictWriter(cf, fieldnames=cols)
        w.writeheader()
        for r in corpus["records"]:
            md = r.get("metadata") or {}
            w.writerow({
                "file_id": r["file_id"], "rel_path": r["rel_path"], "detected_kind": r["sniff"].get("detected_kind", ""),
                "readable": r["readable"], "permissions_octal": r["permissions_octal"], "size_bytes": r["size_bytes"],
                "sha256": r.get("sha256") or "", "family_id": r.get("family_id", ""), "version_label": r.get("version_label", ""),
                "version_status": r.get("version_status", ""), "superseded_by": r.get("superseded_by") or "",
                "chunk_count": r.get("chunk_count", 0), "title": md.get("title") or "", "document_date": md.get("document_date") or "", "doi": md.get("doi") or "",
            })
    write_json(output_dir / "version_lineage.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        **corpus["lineage"],
    })
    write_json(output_dir / "evidence_index.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "chunk_count": len(corpus["chunks"]),
        "chunks": corpus["chunks"],
    })
    write_json(output_dir / "retrieval_candidates.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "question_count": len(retrievals),
        "retrievals": retrievals,
    })
    write_json(output_dir / "exceptions_and_recovery.json", {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "total_exceptions": len(corpus["exceptions"]),
        "exceptions": corpus["exceptions"],
        "version_warnings": corpus["lineage"]["warnings"],
    })

    # Copy standalone replay_qa.py into output_dir
    replay_src = SCRIPT_DIR / "replay_qa.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_qa.py")

    # Save work state & dossier
    write_json(work_dir / "kb_state.json", {
        "case_id": contract["case_id"],
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "contract": contract,
        "tools": tools,
    })
    dossier_md = build_qa_dossier(contract, corpus, retrievals)
    (work_dir / "qa_dossier.md").write_text(dossier_md, encoding="utf-8")

    # Early honest result.json checkpoint
    early_result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": "partial",
        "stage": "stage1_indexed_and_retrieved",
        "generated_at": utc_now_iso(),
        "summary": {
            "total_files_discovered": len(corpus["records"]),
            "total_chunks_indexed": len(corpus["chunks"]),
            "families_count": len(corpus["lineage"]["families"]),
            "questions_discovered": len(retrievals),
            "exceptions_count": len(corpus["exceptions"]),
        },
        "answers": [],
        "artifacts": {
            "corpus_inventory": "corpus_inventory.json",
            "metadata_catalog_csv": "metadata_catalog.csv",
            "directory_tree": "directory_tree.txt",
            "sha256sums": "SHA256SUMS.txt",
            "version_lineage": "version_lineage.json",
            "evidence_index": "evidence_index.json",
            "retrieval_candidates": "retrieval_candidates.json",
            "retrieval_trace": "retrieval_trace.jsonl",
            "exceptions_and_recovery": "exceptions_and_recovery.json",
            "operation_log": "operation_log.jsonl",
            "replay_verifier": "replay_qa.py",
        },
        "sources": [r["rel_path"] for r in corpus["records"]],
        "uncertainty": [
            {"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]}
            for ex in corpus["exceptions"]
        ],
        "change_records": [{"event": "index_built", "chunks": len(corpus["chunks"]), "files": len(corpus["records"])}],
    }
    for cf in contract["output_contract_fields"]:
        if cf not in early_result:
            early_result[cf] = None
    write_json(output_dir / "result.json", early_result)
    append_jsonl(op_log, {"event": "kb_stage1_complete", "files": len(corpus["records"]), "chunks": len(corpus["chunks"]), "questions": len(retrievals)})
    return early_result


def run_adhoc_query(output_dir: pathlib.Path, query: str, top_k: int = 8) -> Dict[str, Any]:
    idx_doc = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    inv_doc = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    ret = HybridVersionRetriever(idx_doc["chunks"], inv_doc["files"]).search(query, top_k_canonical=top_k, top_k_historical=4)
    append_jsonl(output_dir / "retrieval_trace.jsonl", {
        "event": "adhoc_query",
        "query": query,
        "alerts": ret["alerts"],
        "top_canonical": [{"chunk_id": h["chunk_id"], "rel_path": h["rel_path"], "locator": h["locator"], "score": h["score"]} for h in ret["canonical_hits"][:5]],
    })
    return ret


def main() -> int:
    ap = argparse.ArgumentParser(description="Research KB Grounded QA — Stage 1 indexer & version-aware retriever")
    ap.add_argument("--input", help="Input directory containing case.json, task.md, and library files")
    ap.add_argument("--work", help="Working directory (e.g. /app/work)")
    ap.add_argument("--output", required=True, help="Output directory (e.g. /app/output)")
    ap.add_argument("--query", default=None, help="Run an ad-hoc query against an existing index in --output")
    ap.add_argument("--top-k", type=int, default=8, help="Top canonical hits for ad-hoc query")
    args = ap.parse_args()

    if args.query:
        res = run_adhoc_query(pathlib.Path(args.output), args.query, top_k=args.top_k)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if not args.input or not args.work:
        ap.error("--input and --work are required unless --query is specified.")
    res = run_stage1(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps({
        "case_id": res["case_id"],
        "status": res["status"],
        "summary": res["summary"],
        "qa_dossier": str(pathlib.Path(args.work) / "qa_dossier.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
