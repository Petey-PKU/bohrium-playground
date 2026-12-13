#!/usr/bin/env python3
"""Stage-3 Single-Source-of-Truth Materializer & 8-Gate Verifier for challenge-2bfd9194 v2.0.

Key v2.0 upgrades:
- Rebuilds the ENTIRE identity graph, disk library (via atomic staging in /app/work),
  manifest, CSV, lineage, alias pointers (dual-hashed!), SHA256SUMS, handover card,
  repair_actions.jsonl, search_results.json, requirement_coverage.json, and result.json
  from ONE authoritative decision state — ZERO cycles, ZERO disk/JSON desync, ZERO stale fields!
- Evidence-checks LLM metadata overrides against source text (rejects ungrounded values like A09!).
- Preserves restricted POSIX modes (never widens 0600 -> 0644!).
- Runs independent 8-Gate verification BEFORE setting final result.json['status']!
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import pathlib
import re
import shutil
import stat
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib_common import (  # noqa: E402
    append_jsonl,
    normalize_label,
    safe_filename_component,
    sha256_file,
    utc_now_iso,
    write_json_atomic,
    write_text_atomic,
)
from library_identity import build_library_identity  # noqa: E402
from replay_verify import verify_output_bundle  # noqa: E402
from workorder import execute_library_searches, is_placeholder_value  # noqa: E402


def _write_metadata_csv(path: pathlib.Path, rows: List[Dict[str, Any]]) -> None:
    cols = [
        "file_id", "document_id", "source_rel_path", "target_rel_path", "disposition", "detected_kind",
        "size_bytes", "posix_mode", "authorized_for_disclosure", "sha256", "version_status",
        "superseded_by", "doc_type", "title", "title_source", "authors", "authors_source",
        "year", "document_date", "embedded_file_date", "doi", "project_id", "internal_version",
        "access_scope", "retention_policy", "instrument_or_source",
    ]
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})
    os.replace(tmp, path)


_VALID_LOCATOR_RE = re.compile(
    r"^(?:L\d+(?:-L?\d+)?|lines?:L?\d+(?:-L?\d+)?|page:\d+.*|p\.?\s*\d+.*|row:\d+.*|sheet:.+|paragraph:\d+.*|slide:\d+.*|embedded_metadata:.+|content:.+|bibtex:.+|\$.+|md_table:.+)$",
    re.IGNORECASE,
)


def _validate_and_apply_metadata_decisions(
    metadata_map: Dict[str, Dict[str, Any]],
    extractions: Dict[str, Dict[str, Any]],
    by_id: Dict[str, Dict[str, Any]],
    meta_decisions: Dict[str, Any],
    repair_actions: List[Dict[str, Any]],
) -> Tuple[int, List[Dict[str, Any]]]:
    """Apply Stage-3 metadata decisions ONLY when source_file exists, locator is valid,
    AND the proposed value itself is grounded in the source text / evidence quote / embedded meta."""
    applied = 0
    rejected: List[Dict[str, Any]] = []
    by_rel = {r["rel_path"]: r["file_id"] for r in by_id.values()}

    for fid, fdict in (meta_decisions or {}).items():
        if fid not in by_id or not isinstance(fdict, dict):
            continue
        target_fields = metadata_map[fid]["fields"]
        for field_name, spec in fdict.items():
            if not isinstance(spec, dict) or spec.get("value") is None:
                continue
            raw_val = spec["value"]
            if isinstance(raw_val, (dict, list)):
                rejected.append({
                    "file_id": fid,
                    "field": field_name,
                    "proposed_value": str(raw_val)[:120],
                    "source_file": str(spec.get("source_file") or ""),
                    "reason": "REJECTED_INVALID_FIELD_TYPE: scalar string/number expected for metadata field.",
                })
                continue
            val_str = str(raw_val).strip()
            src_file = str(spec.get("source_file") or by_id[fid]["rel_path"]).strip()
            src_loc = str(spec.get("source_locator") or "").strip()
            ev_quote = str(spec.get("evidence_quote") or "").strip()

            # 1. Source file MUST genuinely exist in corpus (NO silent fallback to fid for "ghost"!)
            if src_file not in by_rel:
                rejected.append({
                    "file_id": fid,
                    "field": field_name,
                    "proposed_value": val_str,
                    "source_file": src_file,
                    "reason": f"REJECTED_UNKNOWN_SOURCE_FILE: source_file '{src_file}' does not exist in corpus.",
                })
                continue
            src_fid = by_rel[src_file]

            # 2. Locator must be syntactically valid and (for line locators) within actual file line bounds
            if not src_loc or not _VALID_LOCATOR_RE.match(src_loc):
                rejected.append({
                    "file_id": fid,
                    "field": field_name,
                    "proposed_value": val_str,
                    "source_file": src_file,
                    "reason": f"REJECTED_INVALID_LOCATOR: source_locator '{src_loc}' is missing or malformed.",
                })
                continue

            raw_src_text = (extractions.get(src_fid) or {}).get("text") or ""
            m_line = re.match(r"^(?:lines?:)?L?(\d+)(?:-L?(\d+))?$", src_loc, re.IGNORECASE)
            if m_line:
                src_lines = raw_src_text.splitlines()
                l_s = int(m_line.group(1))
                l_e = int(m_line.group(2)) if m_line.group(2) else l_s
                if l_s < 1 or l_e > max(1, len(src_lines)) or l_s > l_e:
                    rejected.append({
                        "file_id": fid,
                        "field": field_name,
                        "proposed_value": val_str,
                        "source_file": src_file,
                        "reason": f"REJECTED_OUT_OF_BOUNDS_LOCATOR: '{src_loc}' exceeds source line count ({len(src_lines)}).",
                    })
                    continue

            # 3. Proposed VALUE ITSELF must be grounded in source text (and inside evidence_quote if provided!)
            src_text = normalize_label(raw_src_text)
            val_norm = normalize_label(val_str)
            quote_norm = normalize_label(ev_quote)
            emb_str = normalize_label(json.dumps((extractions.get(src_fid) or {}).get("embedded_meta") or {}, ensure_ascii=False))

            grounded = False
            if val_norm and len(val_norm) >= 2:
                if ev_quote:
                    if quote_norm in src_text and val_norm in quote_norm:
                        grounded = True
                elif val_norm in src_text:
                    grounded = True
                if not grounded and src_loc.lower().startswith("embedded_metadata:") and val_norm in emb_str:
                    grounded = True

            if not grounded:
                rejected.append({
                    "file_id": fid,
                    "field": field_name,
                    "proposed_value": val_str,
                    "source_file": src_file,
                    "reason": "REJECTED_UNGROUNDED_OVERRIDE: proposed value is NOT supported by the cited evidence_quote/source text.",
                })
                continue

            old_val = target_fields.get(field_name, {}).get("value")
            # Coerce scalar value cleanly to string for downstream regex parsers (prevents TypeError on int internal_version!)
            stored_val: Any = val_str if isinstance(raw_val, (int, float, bool)) and field_name in ("internal_version", "year", "document_date", "title", "authors", "doi", "project_id") else raw_val
            target_fields[field_name] = {
                "value": stored_val,
                "source_file": src_file,
                "source_locator": src_loc,
                "method": spec.get("method") or "verified_decision_grounded_in_source",
                "confidence": "high",
            }
            applied += 1
            repair_actions.append({
                "action_type": "metadata_recovery",
                "file_id": fid,
                "field": field_name,
                "before_value": old_val,
                "after_value": stored_val,
                "source": f"{src_file}@{src_loc}",
                "status": "applied",
                "recorded_at": utc_now_iso(),
            })

    return applied, rejected


def _materialize_atomic(
    records: List[Dict[str, Any]],
    metadata_map: Dict[str, Dict[str, Any]],
    identity: Dict[str, Any],
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    dir_template: Dict[str, Any],
    custom_target_paths: Dict[str, str],
    op_log: pathlib.Path,
    repair_actions: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build complete library inside output_dir/.staging_library (same filesystem -> zero EXDEV!), verify hashes, then swap atomically."""
    output_dir.mkdir(parents=True, exist_ok=True)
    staging_root = output_dir / f".staging_library_{os.getpid()}"
    if staging_root.exists():
        shutil.rmtree(staging_root)
    staging_root.mkdir(parents=True, exist_ok=True)

    max_stem = int(dir_template.get("max_stem_length", 80))
    used_targets: Set[str] = set()
    placements_by_id: Dict[str, Dict[str, Any]] = {}
    sha256_lines: List[str] = []
    copy_exceptions: List[Dict[str, Any]] = []
    counts = defaultdict(int)

    def unique_target(rel_dir: pathlib.Path, filename: str, sha_prefix: str) -> pathlib.Path:
        stem = safe_filename_component(pathlib.PurePosixPath(filename).stem, max_len=max_stem)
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
            "recovery_action": "Both files preserved without overwrite.",
            "recorded_at": utc_now_iso(),
        })
        return cand2

    # Pass 1: Materialize all non-alias files FIRST so resolved payload targets exist for Pass 2 alias pointers!
    alias_records: List[Dict[str, Any]] = []
    for r in records:
        fid = r["file_id"]
        vinfo = identity["file_version_info"][fid]
        vstatus = vinfo["version_status"]
        doc_id = vinfo["document_id"]
        doc_type = metadata_map[fid]["fields"]["doc_type"]["value"] or "documents_and_notes"
        sha_pref = (r["sha256"] or "nohash")[:8]

        if not r["readable"] or not r.get("authorized_for_processing", True):
            disposition = "skipped_with_reason"
            counts[disposition] += 1
            placements_by_id[fid] = {
                "file_id": fid, "source_rel_path": r["rel_path"], "disposition": disposition,
                "target_rel_path": None, "source_sha256": None, "target_sha256": None,
                "pointer_sha256": None, "resolved_payload_sha256": None, "hash_verified": False,
                "version_status": vstatus, "reason": r.get("disposition_hint") or "unreadable",
            }
            continue

        # Determine target relative path (honor custom_target_paths if provided and safe, stripping redundant leading library/!)
        custom_p = custom_target_paths.get(fid) or custom_target_paths.get(r["rel_path"])
        if custom_p and isinstance(custom_p, str):
            norm_cp = custom_p.strip().lstrip("./")
            if norm_cp.startswith("library/"):
                norm_cp = norm_cp[len("library/"):]
            if norm_cp and not norm_cp.startswith("/") and ".." not in pathlib.PurePosixPath(norm_cp).parts:
                custom_p = norm_cp
            else:
                custom_p = None

        if vstatus == "exact_duplicate_alias" and not custom_p:
            alias_records.append(r)
            continue

        if custom_p:
            cp = pathlib.Path(custom_p)
            target_rel = unique_target(cp.parent, cp.name, sha_pref)
            disposition = "quarantined" if (vstatus == "quarantined_or_unreadable" or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty")) else "ingested"
        elif vstatus == "quarantined_or_unreadable" or r["sniff"].get("is_corrupt") or r["sniff"].get("is_empty"):
            target_rel = unique_target(pathlib.Path("quarantine"), r["filename"], sha_pref)
            disposition = "quarantined"
        elif doc_type == "admin_notes_and_manifests":
            target_rel = unique_target(pathlib.Path("admin_notes"), r["filename"], sha_pref)
            disposition = "ingested"
        elif vstatus in ("superseded", "draft_or_preprint", "alternate_representation_alias", "obsolete_no_replacement"):
            target_rel = unique_target(pathlib.Path("versions_archive") / doc_id, f"{vstatus}__{r['filename']}", sha_pref)
            disposition = "ingested"
        elif vstatus == "fork_conflict":
            target_rel = unique_target(pathlib.Path("conflicts_review") / doc_id, r["filename"], sha_pref)
            disposition = "ingested"
        else:
            target_rel = unique_target(pathlib.Path("canonical") / safe_filename_component(doc_type), r["filename"], sha_pref)
            disposition = "ingested"

        target_abs = staging_root / target_rel
        target_abs.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(r["abs_path"], target_abs)
            # NEVER widen restricted permissions (e.g. keep 0600 as 0600, only ensure owner-readable!)
            cur_mode = stat.S_IMODE(target_abs.stat().st_mode)
            if (cur_mode & 0o400) == 0:
                os.chmod(target_abs, cur_mode | 0o400)

            post_sha, post_err = sha256_file(target_abs)
            verified = (post_err is None) and (post_sha == r["sha256"])
            if not verified:
                copy_exceptions.append({"error_code": "ERR_HASH_MISMATCH", "file_id": fid, "path": r["rel_path"], "severity": "critical", "reason": f"expected={r['sha256']} actual={post_sha}", "recovery_action": "Re-copy and verify storage.", "recorded_at": utc_now_iso()})
            else:
                sha256_lines.append(f"{post_sha}  library/{target_rel.as_posix()}")

            if disposition == "quarantined":
                write_json_atomic(target_abs.with_name(target_abs.name + ".quarantine.json"), {"file_id": fid, "source_rel_path": r["rel_path"], "sha256": post_sha, "sniff": r["sniff"], "recorded_at": utc_now_iso()})

            counts[disposition] += 1
            placements_by_id[fid] = {
                "file_id": fid, "source_rel_path": r["rel_path"], "disposition": disposition,
                "target_rel_path": f"library/{target_rel.as_posix()}", "source_sha256": r["sha256"],
                "target_sha256": post_sha, "pointer_sha256": None, "resolved_payload_sha256": post_sha,
                "hash_verified": verified, "version_status": vstatus, "reason": None,
            }
            append_jsonl(op_log, {"event": "materialized", "file_id": fid, "disposition": disposition, "target": f"library/{target_rel.as_posix()}", "sha256": post_sha, "hash_verified": verified})
        except OSError as exc:
            disposition = "skipped_with_reason"
            counts[disposition] += 1
            code = "ERR_DISK_SPACE" if getattr(exc, "errno", None) == 28 else "ERR_COPY_FAILED"
            copy_exceptions.append({"error_code": code, "file_id": fid, "path": r["rel_path"], "severity": "error", "reason": str(exc), "recovery_action": "Check disk space and retry.", "recorded_at": utc_now_iso()})
            placements_by_id[fid] = {
                "file_id": fid, "source_rel_path": r["rel_path"], "disposition": disposition,
                "target_rel_path": None, "source_sha256": r["sha256"], "target_sha256": None,
                "pointer_sha256": None, "resolved_payload_sha256": None, "hash_verified": False,
                "version_status": vstatus, "reason": str(exc),
            }

    # Pass 2: Materialize exact_duplicate_alias pointers with DUAL-HASH verification (pointer_sha256 + resolved_payload_sha256)!
    for r in alias_records:
        fid = r["file_id"]
        vinfo = identity["file_version_info"][fid]
        doc_id = vinfo["document_id"]
        sha_pref = (r["sha256"] or "nohash")[:8]
        resolved_fid = vinfo["superseded_by"]
        resolved_p = placements_by_id.get(resolved_fid) or {}
        target_rel = unique_target(pathlib.Path("duplicates_aliases") / doc_id, r["filename"] + ".alias.json", sha_pref)
        target_abs = staging_root / target_rel
        target_abs.parent.mkdir(parents=True, exist_ok=True)
        pointer_obj = {
            "alias_file_id": fid,
            "document_id": doc_id,
            "original_source_path": r["rel_path"],
            "source_sha256": r["sha256"],
            "resolved_file_id": resolved_fid,
            "resolved_target_rel_path": resolved_p.get("target_rel_path"),
            "resolved_payload_sha256": resolved_p.get("target_sha256"),
            "canonical_file_id": vinfo["canonical_file_id"],
            "relation": "exact_duplicate_of",
            "recorded_at": utc_now_iso(),
        }
        write_json_atomic(target_abs, pointer_obj)
        ptr_sha, _ = sha256_file(target_abs)
        payload_ok = bool(resolved_p.get("target_sha256") and resolved_p["target_sha256"] == r["sha256"])
        if ptr_sha:
            sha256_lines.append(f"{ptr_sha}  library/{target_rel.as_posix()}")

        disposition = "deduplicated_alias"
        counts[disposition] += 1
        placements_by_id[fid] = {
            "file_id": fid, "source_rel_path": r["rel_path"], "disposition": disposition,
            "target_rel_path": f"library/{target_rel.as_posix()}", "source_sha256": r["sha256"],
            "target_sha256": ptr_sha, "pointer_sha256": ptr_sha,
            "resolved_payload_sha256": resolved_p.get("target_sha256"),
            "resolved_file_id": resolved_fid, "hash_verified": payload_ok,
            "version_status": "exact_duplicate_alias",
            "reason": f"Exact byte duplicate of {resolved_fid}; dual-hashed alias pointer written.",
        }
        repair_actions.append({
            "action_type": "alias_deduplication_recovery",
            "file_id": fid,
            "resolved_file_id": resolved_fid,
            "source_sha256": r["sha256"],
            "pointer_sha256": ptr_sha,
            "status": "applied" if payload_ok else "failed",
            "recorded_at": utc_now_iso(),
        })

    # Atomic same-filesystem swap staging_library -> /app/output/library!
    # NEVER destroy a previous valid library if copy_exceptions contain critical/error failures!
    lib_root = output_dir / "library"
    backup_root = output_dir / f".prev_library_backup_{os.getpid()}"
    has_copy_failure = any(e.get("severity") in ("error", "critical") for e in copy_exceptions)
    if has_copy_failure and lib_root.exists():
        shutil.rmtree(staging_root, ignore_errors=True)
        append_jsonl(op_log, {"event": "atomic_swap_aborted_preserving_prior_library", "copy_errors": len(copy_exceptions)})
    else:
        if backup_root.exists():
            shutil.rmtree(backup_root)
        if lib_root.exists():
            os.replace(lib_root, backup_root)
        try:
            os.replace(staging_root, lib_root)
            if backup_root.exists():
                shutil.rmtree(backup_root)
        except Exception:
            if backup_root.exists() and not lib_root.exists():
                os.replace(backup_root, lib_root)
            raise
        write_text_atomic(output_dir / "SHA256SUMS.txt", "\n".join(sorted(sha256_lines)) + ("\n" if sha256_lines else ""))
        tree_lines = ["library/"]
        for p in sorted(lib_root.rglob("*")):
            rel = p.relative_to(lib_root)
            indent = "  " * len(rel.parts)
            tree_lines.append(f"{indent}{rel.name}{'/' if p.is_dir() else f'  ({p.stat().st_size} B)'}")
        write_text_atomic(output_dir / "directory_tree.txt", "\n".join(tree_lines) + "\n")

    return {
        "placements_by_id": placements_by_id,
        "counts": dict(counts),
        "copy_exceptions": copy_exceptions,
        "sha256_count": len(sha256_lines),
    }


def _bind_known_contract_field(
    field_name: str,
    summary_obj: Dict[str, Any],
    manifest_obj: Dict[str, Any],
    lineage_obj: Dict[str, Any],
    exc_list: List[Dict[str, Any]],
    handover_card: Dict[str, Any],
    search_results: List[Dict[str, Any]],
    repair_actions: List[Dict[str, Any]],
    req_coverage: Dict[str, Any],
    custom_values: Dict[str, Any],
) -> Any:
    """Bind output_contract field ONLY to genuine structures — NEVER generic placeholders!"""
    if field_name in custom_values:
        return custom_values[field_name]
    low = field_name.lower()
    if low in ("summary", "library_summary", "archive_summary"):
        return summary_obj
    if low in ("case_id", "status", "stage", "artifacts", "sources", "uncertainty", "change_records"):
        return "__CORE_RESULT_FIELD__"
    if low in ("inventory", "manifest", "file_list", "files", "catalog"):
        return manifest_obj["files"]
    if low in ("version_lineage", "lineage", "versions", "families", "documents"):
        return lineage_obj
    if low in ("exceptions", "errors", "exceptions_and_recovery", "failures"):
        return exc_list
    if low in ("search_results", "searches"):
        return search_results
    if low in ("repair_actions", "recovery_operations", "repairs"):
        return repair_actions
    if low in ("archive_handover_card", "handover", "archive"):
        return handover_card
    if low in ("requirement_coverage", "coverage"):
        return req_coverage
    if low == "directory_tree":
        return "directory_tree.txt"
    if low in ("sha256sums", "checksums"):
        return "SHA256SUMS.txt"
    # Unknown field (e.g. 'answers' or custom schema): leave None so Gate G7 catches it unless populated in reviewed_decisions.json!
    return None


def finalize_and_verify(
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    decisions_path: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    op_log = output_dir / "operation_log.jsonl"
    state = json.loads((work_dir / "steward_state.json").read_text(encoding="utf-8"))
    workorder = json.loads((work_dir / "workorder_plan.json").read_text(encoding="utf-8"))
    inv = json.loads((work_dir / "immutable_inventory.json").read_text(encoding="utf-8"))
    ev = json.loads((work_dir / "extracted_evidence.json").read_text(encoding="utf-8"))
    prop = json.loads((work_dir / "proposed_actions.json").read_text(encoding="utf-8"))

    records: List[Dict[str, Any]] = inv["records"]
    by_id = {r["file_id"]: r for r in records}
    extractions: Dict[str, Dict[str, Any]] = ev["extractions"]
    metadata_map: Dict[str, Dict[str, Any]] = json.loads(json.dumps(ev["metadata_map"]))
    texts = {fid: (d.get("text") or "") for fid, d in extractions.items()}
    exceptions: List[Dict[str, Any]] = list(prop["exceptions"])
    repair_actions: List[Dict[str, Any]] = []

    PROTECTED_SYSTEM_KEYS = {
        "case_id", "status", "stage", "finalized_at", "summary", "artifacts",
        "sources", "uncertainty", "change_records", "verification", "decisions_applied",
    }

    decisions: Dict[str, Any] = {}
    has_decisions_file = bool(decisions_path and decisions_path.is_file())
    if has_decisions_file:
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        append_jsonl(op_log, {"event": "loaded_decisions", "path": str(decisions_path)})

    # Support both v2.0 reviewed_decisions.json and v1.0 llm_overrides.json keys cleanly
    meta_dec = decisions.get("metadata_decisions") or decisions.get("metadata_overrides") or {}
    ver_dec = decisions.get("version_decisions") or decisions.get("version_overrides") or []
    custom_paths = decisions.get("custom_target_paths") or {}
    raw_custom_cf = decisions.get("contract_field_values") or decisions.get("contract_field_overrides") or {}
    custom_cf: Dict[str, Any] = {}
    rejected_cf_overwrites: List[str] = []
    if isinstance(raw_custom_cf, dict):
        for k, v in raw_custom_cf.items():
            if k in PROTECTED_SYSTEM_KEYS:
                rejected_cf_overwrites.append(k)
            else:
                custom_cf[k] = v
    if decisions.get("search_answers") and "answers" not in custom_cf:
        custom_cf["answers"] = decisions["search_answers"]
    for bad_k in rejected_cf_overwrites:
        exceptions.append({
            "error_code": "ERR_PROTECTED_FIELD_OVERWRITE",
            "file_id": None,
            "path": "reviewed_decisions.json",
            "severity": "error",
            "reason": f"Rejected attempt to overwrite protected system field '{bad_k}' via contract_field_values.",
            "recovery_action": "Remove system keys (case_id, status, summary, artifacts, verification) from contract_field_values.",
            "recorded_at": utc_now_iso(),
        })

    # 1. Validate & apply grounded metadata decisions (reject ungrounded inventions!)
    applied_meta, rejected_meta = _validate_and_apply_metadata_decisions(metadata_map, extractions, by_id, meta_dec, repair_actions)
    for rej in rejected_meta:
        exceptions.append({
            "error_code": "ERR_UNGROUNDED_METADATA_OVERRIDE",
            "file_id": rej["file_id"],
            "path": rej["source_file"],
            "severity": "error",
            "reason": rej["reason"],
            "recovery_action": "Provide exact evidence_quote containing the proposed value in an existing source file with a valid locator.",
            "recorded_at": utc_now_iso(),
        })

    # 2. Rebuild ENTIRE identity & partial-order version DAG cleanly from scratch!
    identity = build_library_identity(records, extractions, metadata_map, verified_decisions=ver_dec)
    dec_outcomes = identity.get("decision_outcomes") or []
    adjudicated_fids: Set[str] = set()
    for outc in dec_outcomes:
        d_obj = outc.get("decision") or {}
        st_out = outc.get("status", "applied")
        if st_out == "applied":
            for fk in ("newer_file_id", "older_file_id", "canonical_file_id", "alias_file_id"):
                if d_obj.get(fk):
                    adjudicated_fids.add(str(d_obj[fk]))
        repair_actions.append({
            "action_type": "version_adjudication",
            "decision": d_obj,
            "status": st_out,
            "reason": outc.get("reason"),
            "recorded_at": utc_now_iso(),
        })

    # Mark resolved ambiguities (fixes P1 permanent-blocking bug when agent resolved via file_id or resolved_ambiguities!)
    resolved_amb_ids = set(str(x) for x in (decisions.get("resolved_ambiguities") or []))
    for ex in exceptions:
        if ex.get("error_code") == "ERR_AMBIGUOUS_BASENAME_REF":
            iid = str(ex.get("issue_id") or "")
            cands = set(str(c) for c in (ex.get("candidates") or []))
            if (iid and iid in resolved_amb_ids) or (cands and cands & adjudicated_fids):
                ex["severity"] = "info"
                ex["resolution_status"] = "resolved"
                repair_actions.append({
                    "action_type": "ambiguity_resolution",
                    "issue_id": iid or ex.get("path"),
                    "candidates": sorted(cands),
                    "status": "applied",
                    "recorded_at": utc_now_iso(),
                })

    # 3. Re-execute workorder searches against FINAL repaired identity AND adjudicated metadata_map!
    search_results = execute_library_searches(workorder["searches_and_questions"], records, texts, identity, metadata_map=metadata_map)

    # 4. Atomically materialize final library from ONE authoritative state!
    mat = _materialize_atomic(
        records, metadata_map, identity, work_dir, output_dir,
        prop.get("directory_template") or {}, custom_paths, op_log, repair_actions,
    )
    exceptions.extend(mat["copy_exceptions"])

    # 5. Build ALL derived JSON/CSV/JSONL artifacts from final state
    manifest_items: List[Dict[str, Any]] = []
    csv_rows: List[Dict[str, Any]] = []
    metadata_conflicts: List[Dict[str, Any]] = []
    for r in records:
        fid = r["file_id"]
        p = mat["placements_by_id"][fid]
        vi = identity["file_version_info"][fid]
        mf = metadata_map[fid]["fields"]
        for c in metadata_map[fid]["conflicts"]:
            metadata_conflicts.append({"file_id": fid, "source_rel_path": r["rel_path"], **c})
        manifest_items.append({
            "file_id": fid,
            "document_id": vi["document_id"],
            "content_id": (r["sha256"] or "")[:16] or None,
            "source_rel_path": r["rel_path"],
            "target_rel_path": p["target_rel_path"],
            "origin_archive": r["origin_archive"],
            "disposition": p["disposition"],
            "readable": r["readable"],
            "posix_mode": r["posix_mode"],
            "declared_access_policy": r.get("declared_access_policy"),
            "effective_readability": r.get("effective_readability"),
            "authorized_for_processing": r.get("authorized_for_processing"),
            "authorized_for_disclosure": r.get("authorized_for_disclosure"),
            "is_symlink": r["is_symlink"],
            "symlink_target": r["symlink_target"],
            "size_bytes": r["size_bytes"],
            "mtime_iso": r["mtime_iso"],
            "source_sha256": r["sha256"],
            "target_sha256": p["target_sha256"],
            "pointer_sha256": p.get("pointer_sha256"),
            "resolved_payload_sha256": p.get("resolved_payload_sha256"),
            "resolved_file_id": p.get("resolved_file_id"),
            "hash_verified": p["hash_verified"],
            "sniff": r["sniff"],
            "extraction_method": extractions[fid].get("method"),
            "extraction_truncated": extractions[fid].get("truncated"),
            "version_status": vi["version_status"],
            "canonical_file_id": vi["canonical_file_id"],
            "superseded_by": vi["superseded_by"],
            "superseded_by_ids": vi.get("superseded_by_ids") or [],
            "metadata": mf,
        })
        def _v(k: str) -> str:
            x = mf.get(k)
            return str(x.get("value")) if isinstance(x, dict) and x.get("value") is not None else ""
        def _s(k: str) -> str:
            x = mf.get(k)
            return f"{x['source_file']}@{x['source_locator']}" if isinstance(x, dict) and x.get("source_file") else ""
        csv_rows.append({
            "file_id": fid, "document_id": vi["document_id"], "source_rel_path": r["rel_path"],
            "target_rel_path": p["target_rel_path"] or "", "disposition": p["disposition"],
            "detected_kind": r["sniff"]["detected_kind"], "size_bytes": r["size_bytes"],
            "posix_mode": r["posix_mode"], "authorized_for_disclosure": r.get("authorized_for_disclosure"),
            "sha256": r["sha256"] or "", "version_status": vi["version_status"],
            "superseded_by": ";".join(vi.get("superseded_by_ids") or ([vi["superseded_by"]] if vi.get("superseded_by") else [])),
            "doc_type": _v("doc_type"),
            "title": _v("title"), "title_source": _s("title"), "authors": _v("authors"), "authors_source": _s("authors"),
            "year": _v("year"), "document_date": _v("document_date"), "embedded_file_date": _v("embedded_file_date"),
            "doi": _v("doi"), "project_id": _v("project_id"), "internal_version": _v("internal_version"),
            "access_scope": _v("access_scope"), "retention_policy": _v("retention_policy"), "instrument_or_source": _v("instrument_or_source"),
        })

    acct = {
        "total_discovered": len(records),
        "ingested": mat["counts"].get("ingested", 0),
        "deduplicated_alias": mat["counts"].get("deduplicated_alias", 0),
        "quarantined": mat["counts"].get("quarantined", 0),
        "skipped_with_reason": mat["counts"].get("skipped_with_reason", 0),
    }
    acct["conservation_holds"] = (acct["ingested"] + acct["deduplicated_alias"] + acct["quarantined"] + acct["skipped_with_reason"] == acct["total_discovered"])

    manifest_obj = {
        "schema_version": "research-library-steward/v2",
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "input_dir": state["input_dir"],
        "control_files_excluded": inv["control_files_excluded"],
        "empty_directories": inv["empty_directories"],
        "tools_detected": state["tools"],
        "accounting": acct,
        "files": manifest_items,
    }
    lineage_obj = {
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "documents": identity["documents"],
        "exact_duplicate_groups": identity["exact_duplicate_groups"],
        "alternate_representation_groups": identity["alternate_representation_groups"],
        "alias_index": identity["alias_index"],
        "admin_directives": identity["admin_directives"],
        "ambiguities": identity["ambiguities"],
        "warnings": identity["warnings"],
    }
    exc_obj = {
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "total_exceptions": len(exceptions),
        "exceptions": exceptions,
        "metadata_conflicts": metadata_conflicts,
        "version_warnings": identity["warnings"],
        "rejected_overrides": rejected_meta,
    }
    handover_card = {
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "archive_root": "library/",
        "preservation_summary": {
            "total_discovered": len(records),
            "logical_documents": len(identity["documents"]),
            "canonical_current_count": sum(1 for m in manifest_items if m["version_status"] == "canonical_current"),
            "historical_or_obsolete_preserved": sum(1 for m in manifest_items if m["version_status"] in ("superseded", "draft_or_preprint", "alternate_representation_alias", "obsolete_no_replacement")),
            "exact_duplicates_aliased": acct["deduplicated_alias"],
            "fork_conflicts_count": sum(1 for d in identity["documents"] if d["fork_conflict"]),
            "quarantined_count": acct["quarantined"],
            "skipped_with_reason_count": acct["skipped_with_reason"],
            "sha256_verified_entries": mat["sha256_count"],
        },
        "retention_policy": workorder["rules"].get("retention_policy") or "Preserved canonical, historical, alias, and quarantine tiers; confirm institutional retention window before purge.",
        "access_and_permissions": {
            "policy_from_case": workorder["rules"].get("permissions_policy"),
            "unreadable_items": [m["source_rel_path"] for m in manifest_items if not m["readable"]],
            "restricted_disclosure_items": [m["source_rel_path"] for m in manifest_items if not m["authorized_for_disclosure"]],
        },
        "replay_command": "python3 replay_verify.py --output-dir . --input-dir /input",
    }

    summary_obj = {
        "total_discovered": len(records),
        "accounting": acct,
        "logical_documents": len(identity["documents"]),
        "exact_duplicate_groups": len(identity["exact_duplicate_groups"]),
        "alternate_representation_groups": len(identity["alternate_representation_groups"]),
        "searches_executed": len(search_results),
        "repair_actions_count": len(repair_actions),
        "exceptions_count": len(exceptions),
        "fork_conflicts_count": sum(1 for d in identity["documents"] if d["fork_conflict"]),
    }

    # PUBLISH ORDER FIX (A-P0-03): Write ALL core deliverable files FIRST before checking deliver_required_file!
    write_json_atomic(output_dir / "manifest.json", manifest_obj)
    write_json_atomic(output_dir / "metadata_catalog.json", {"case_id": workorder["case_id"], "generated_at": utc_now_iso(), "total_files": len(manifest_items), "metadata_conflicts": metadata_conflicts, "records": [{"file_id": m["file_id"], "document_id": m["document_id"], "source_rel_path": m["source_rel_path"], "metadata": m["metadata"]} for m in manifest_items]})
    _write_metadata_csv(output_dir / "metadata_catalog.csv", csv_rows)
    write_json_atomic(output_dir / "version_lineage.json", lineage_obj)
    write_json_atomic(output_dir / "exceptions_and_recovery.json", exc_obj)
    write_json_atomic(output_dir / "archive_handover_card.json", handover_card)
    write_json_atomic(output_dir / "search_results.json", {"case_id": workorder["case_id"], "generated_at": utc_now_iso(), "results": search_results})
    write_text_atomic(output_dir / "repair_actions.jsonl", "\n".join(json.dumps(a, ensure_ascii=False) for a in repair_actions) + ("\n" if repair_actions else ""))
    replay_src = SCRIPT_DIR / "replay_verify.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_verify.py")

    # Persist authoritative immutable workorder contract snapshot so independent replay enforces EXACT same rules!
    expected_cf_names = [c["name"] for c in workorder["output_contract_fields"]]
    expected_cf_types = {c["name"]: c.get("expected_type") for c in workorder["output_contract_fields"]}
    workorder_contract_snapshot = {
        "case_id": workorder["case_id"],
        "output_contract_fields": workorder["output_contract_fields"],
        "required_output_files": workorder["required_output_files"],
        "query_ids": [q["query_id"] for q in workorder["searches_and_questions"]],
        "custom_target_paths": custom_paths,
    }
    write_json_atomic(output_dir / "workorder_contract.json", workorder_contract_snapshot)

    # Check semantic review completion (A-P0-02: never claim completed without review when questions/review items exist!)
    needs_review = bool(workorder["searches_and_questions"]) or any(d["fork_conflict"] for d in identity["documents"])
    review_flag = decisions.get("review_completed") if has_decisions_file else None
    review_incomplete = (review_flag is False) or (needs_review and review_flag is not True)

    planned_final_files = {"result.json", "requirement_coverage.json", "handover_report.md", "verification_report.json", "workorder_contract.json"}
    reqs_out: List[Dict[str, Any]] = []
    has_questions = len(workorder["searches_and_questions"]) > 0
    for req in workorder["requirements"]:
        rc = dict(req)
        op = rc["operation"]
        if op in ("inventory_and_audit", "identity_and_version_repair", "materialize_and_archive"):
            rc["status"] = "completed"
            rc["evidence_refs"] = ["manifest.json", "version_lineage.json", "SHA256SUMS.txt"]
        elif op == "execute_search_or_question":
            rc["status"] = "completed"
            rc["evidence_refs"] = ["search_results.json"]
        elif op == "deliver_required_file":
            art = rc.get("required_artifact") or ""
            exists_now = (output_dir / art).exists() or (art in planned_final_files)
            rc["status"] = "completed" if exists_now else "missing_material"
            rc["evidence_refs"] = [art] if exists_now else []
        elif op == "populate_contract_field":
            fn = rc.get("required_result_field") or ""
            bound = _bind_known_contract_field(fn, summary_obj, manifest_obj, lineage_obj, exceptions, handover_card, search_results, repair_actions, {}, custom_cf)
            req_nonempty = (fn.lower() in ("answers", "qa_answers", "search_results", "searches") and has_questions) or (
                fn.lower() in ("recovery_operations", "repair_actions") and bool(identity["exact_duplicate_groups"] or ver_dec or applied_meta)
            )
            rc["status"] = "unresolved" if is_placeholder_value(bound, field_name=fn, require_non_empty=req_nonempty) else "completed"
            rc["evidence_refs"] = [f"result.json#/{fn}"] if rc["status"] == "completed" else []
        reqs_out.append(rc)

    if review_incomplete:
        reqs_out.append({
            "requirement_id": f"R{len(reqs_out) + 1:02d}",
            "operation": "semantic_review",
            "source_locator": "SKILL.md#/Stage3",
            "required_result_field": None,
            "required_artifact": None,
            "detail": "Semantic review in /app/work/reviewed_decisions.json with review_completed=true required for workorders with questions or conflicts.",
            "status": "unresolved",
            "evidence_refs": [],
        })

    req_coverage = {
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "expected_contract_fields": expected_cf_names,
        "expected_contract_types": expected_cf_types,
        "required_output_files": workorder["required_output_files"],
        "review_completed": not review_incomplete,
        "requirements": reqs_out,
    }
    write_json_atomic(output_dir / "requirement_coverage.json", req_coverage)

    # Assemble FRESH result.json with provisional status='partial' FIRST (NEVER leave completed on crash!)
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exceptions)
    has_fork = any(d.get("fork_conflict") for d in identity["documents"])
    has_unresolved_req = any(r["status"] != "completed" for r in reqs_out)
    eligible_for_completed = not (has_blocking or has_fork or has_unresolved_req or review_incomplete)

    result: Dict[str, Any] = {
        "case_id": workorder["case_id"],
        "status": "partial",
        "stage": "stage4_verifying",
        "finalized_at": utc_now_iso(),
        "summary": summary_obj,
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
            "search_results": "search_results.json",
            "repair_actions": "repair_actions.jsonl",
            "requirement_coverage": "requirement_coverage.json",
            "workorder_contract": "workorder_contract.json",
            "operation_log": "operation_log.jsonl",
            "handover_report": "handover_report.md",
            "verification_report": "verification_report.json",
            "replay_verifier": "replay_verify.py",
        },
        "sources": [m["source_rel_path"] for m in manifest_items],
        "uncertainty": [
            {"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]}
            for ex in exceptions
            if ex["severity"] in ("warning", "error", "critical")
        ] + list(decisions.get("uncertainty_notes") or []),
        "change_records": [
            {"file_id": p["file_id"], "source": p["source_rel_path"], "target": p["target_rel_path"], "disposition": p["disposition"], "hash_verified": p["hash_verified"]}
            for p in mat["placements_by_id"].values()
        ],
        "decisions_applied": {
            "review_completed": not review_incomplete,
            "metadata_applied": applied_meta,
            "metadata_rejected": len(rejected_meta),
            "version_decisions_applied": sum(1 for o in dec_outcomes if o.get("status") == "applied"),
            "version_decisions_rejected": sum(1 for o in dec_outcomes if o.get("status") != "applied"),
        },
    }

    # Bind ALL declared output_contract fields cleanly (PROTECTED system keys cannot be overwritten!)
    for cf_name in expected_cf_names:
        val = _bind_known_contract_field(cf_name, result["summary"], manifest_obj, lineage_obj, exceptions, handover_card, search_results, repair_actions, req_coverage, custom_cf)
        if val is not None and val != "__CORE_RESULT_FIELD__":
            result[cf_name] = val
    for k, v in custom_cf.items():
        if k not in PROTECTED_SYSTEM_KEYS:
            result[k] = v

    write_text_atomic(output_dir / "handover_report.md", _render_handover_report(result, manifest_obj, lineage_obj, exc_obj, search_results, None))
    write_json_atomic(output_dir / "verification_report.json", {"overall_pass": False, "passed_gates": 0, "total_gates": 8, "gates": [], "note": "verifying"})
    write_json_atomic(output_dir / "result.json", result)

    # Run Independent 8-Gate Verification BEFORE locking final status!
    input_dir = pathlib.Path(state["input_dir"])
    vreport = verify_output_bundle(
        output_dir,
        input_dir=input_dir if input_dir.is_dir() else None,
        expected_contract_fields=expected_cf_names,
        expected_required_files=workorder["required_output_files"],
    )
    final_status = "completed" if (vreport["overall_pass"] and eligible_for_completed) else "partial"
    result["status"] = final_status
    result["stage"] = "stage4_finalized_and_verified"
    if not vreport["overall_pass"]:
        result["uncertainty"].append({"code": "VERIFICATION_GATES_FAILED", "path": "verification_report.json", "detail": f"Passed {vreport['passed_gates']}/{vreport['total_gates']} gates."})
    if review_incomplete:
        result["uncertainty"].append({"code": "INCOMPLETE_SEMANTIC_REVIEW", "path": "reviewed_decisions.json", "detail": "Set review_completed: true in /app/work/reviewed_decisions.json after reviewing workorder questions/conflicts."})

    result["verification"] = {
        "overall_pass": vreport["overall_pass"],
        "passed_gates": vreport["passed_gates"],
        "total_gates": vreport["total_gates"],
    }
    write_json_atomic(output_dir / "result.json", result)
    # Re-run fast verification on locked final status so verification_report.json matches independent replay 100%!
    vreport_final = verify_output_bundle(
        output_dir,
        input_dir=input_dir if input_dir.is_dir() else None,
        expected_contract_fields=expected_cf_names,
        expected_required_files=workorder["required_output_files"],
    )
    if not vreport_final["overall_pass"] and result["status"] == "completed":
        result["status"] = "partial"
        result["verification"] = {
            "overall_pass": vreport_final["overall_pass"],
            "passed_gates": vreport_final["passed_gates"],
            "total_gates": vreport_final["total_gates"],
        }
        write_json_atomic(output_dir / "result.json", result)
    write_json_atomic(output_dir / "verification_report.json", vreport_final)
    write_text_atomic(output_dir / "handover_report.md", _render_handover_report(result, manifest_obj, lineage_obj, exc_obj, search_results, vreport_final))
    append_jsonl(op_log, {"event": "stage4_verified", "overall_pass": vreport_final["overall_pass"], "passed_gates": vreport_final["passed_gates"], "total_gates": vreport_final["total_gates"], "status": result["status"]})
    vreport_final["final_status"] = result["status"]
    vreport_final["requirements_completed"] = sum(1 for r in reqs_out if r["status"] == "completed")
    vreport_final["requirements_total"] = len(reqs_out)
    vreport_final["unresolved_items"] = [r["requirement_id"] for r in reqs_out if r["status"] != "completed"]
    return vreport_final


def _render_handover_report(
    result: Dict[str, Any],
    manifest: Dict[str, Any],
    lineage: Dict[str, Any],
    exc_doc: Dict[str, Any],
    search_results: List[Dict[str, Any]],
    vreport: Optional[Dict[str, Any]],
) -> str:
    acct = manifest["accounting"]
    lines = [
        f"# Research Library Repair, Versioning & Archiving Handover Report — `{result['case_id']}`",
        "",
        f"- **Status**: `{result['status']}` | **Verification**: `{vreport['passed_gates']}/{vreport['total_gates']} (pass={vreport['overall_pass']})`" if vreport else f"- **Status**: `{result['status']}`",
        f"- **File Conservation**: `{acct['ingested']} ingested + {acct['deduplicated_alias']} deduplicated_alias + {acct['quarantined']} quarantined + {acct['skipped_with_reason']} skipped_with_reason = {acct['total_discovered']} total` (`conservation_holds={acct['conservation_holds']}`)",
        "",
        "## 1. Logical Documents, Aliases & Administrative Version Lineage",
    ]
    for doc in lineage.get("documents", []):
        lines.append(f"- **{doc['document_id']}** (Canonical: `{doc['canonical_path']}`, ForkConflict=`{doc['fork_conflict']}`)")
        for m in doc.get("members", []):
            lines.append(f"  - `{m['file_id']}` `{m['rel_path']}` — `{m['version_status']}` (superseded_by=`{m['superseded_by']}`, sha256=`{m['sha256_prefix']}`)")
    if search_results:
        lines.append("\n## 2. Workorder Searches & Recovery Verification")
        for sr in search_results:
            top = sr["hits"][0]["source_rel_path"] if sr["hits"] else "None"
            lines.append(f"- `{sr['query_id']}` (`{sr['status']}`): {sr['query']} -> top hit `{top}`")
    lines.append("\n## 3. Exceptions & Recovery Actions")
    if not exc_doc.get("exceptions"):
        lines.append("- None.")
    else:
        for ex in exc_doc["exceptions"]:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> **Recovery**: {ex['recovery_action']}")
    lines.append("\n## 4. Independent Replay Command\n```bash\npython3 replay_verify.py --output-dir . --input-dir /input\n```")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Research Library Steward v2.0 — Stage 4 materialize & verify")
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--decisions", default=None, help="Path to reviewed_decisions.json (fallback: llm_overrides.json)")
    args = ap.parse_args()

    work_dir = pathlib.Path(args.work)
    dec_path: Optional[pathlib.Path] = None
    if args.decisions:
        dec_path = pathlib.Path(args.decisions)
    elif (work_dir / "reviewed_decisions.json").is_file():
        dec_path = work_dir / "reviewed_decisions.json"
    elif (work_dir / "llm_overrides.json").is_file():
        dec_path = work_dir / "llm_overrides.json"

    vreport = finalize_and_verify(work_dir, pathlib.Path(args.output), dec_path)
    failed = [g for g in vreport["gates"] if not g["passed"]]
    print(json.dumps({
        "status": vreport.get("final_status"),
        "overall_pass": vreport["overall_pass"],
        "passed_gates": f"{vreport['passed_gates']}/{vreport['total_gates']}",
        "requirements_completed": vreport.get("requirements_completed"),
        "requirements_total": vreport.get("requirements_total"),
        "unresolved_items": vreport.get("unresolved_items", []),
        "failed_gates": [{"gate": g["gate"], "issues": g["issues"]} for g in failed],
    }, ensure_ascii=False, indent=2))
    return 0 if vreport["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
