#!/usr/bin/env python3
"""Independent 8-Gate Reproducible Output Verifier for research-library-steward (v3.0).

Run standalone against `/app/output` and `/input`:
    python3 replay_verify.py --output-dir /app/output --input-dir /input

Key v3.0 guarantees:
- Loads immutable `workorder_contract.json` so standalone CLI replay enforces the EXACT same
  case_id, native contract fields/types/nullability, closed-schema rules, required files,
  and requested recovery operations!
- G1: Core artifacts + case required_output_files present & valid JSON.
- G2: Independent `/input` scan (handles `chmod 000` dirs & symlink loops) verifying 100% file
      conservation, input SHA-256 non-mutation, and zero disclosure leak for restricted files.
- G3: Full SHA256SUMS verification across materialized files, dual-hashed alias pointers,
      AND executed recovery/restore operations at their exact output-relative destinations!
- G4: Version DAG acyclicity, full member coverage, joint canonical/alias integrity.
- G5: Metadata provenance integrity & metadata_catalog.csv completeness.
- G6: Exception, operation, fork-conflict & honest status checks (no artificial `review_completed` blocker!).
- G7: Native `output_contract` compliance (exact `case_id`, nullable-aware type checks,
      closed-schema `additionalProperties: false` enforcement, zero placeholders).
- G8: Operation log & handover report completeness.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import pathlib
import re
import stat
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

_STRICT_PLACEHOLDER_RE = re.compile(
    r"^(?:todo|tbd|placeholder|pending|stub|\.\.\.|populated\s+in\s+stage\s*\d.*|refine\s+via\s+llm_overrides.*|see\s+manifest(?:\.json)?)$",
    re.IGNORECASE,
)


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _is_within(child: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _scan_input_paths(input_dir: pathlib.Path, control_excluded: Set[str]) -> Tuple[Set[str], List[str]]:
    """Independently scan /input without crashing on chmod 000 subdirs or symlink cycles!"""
    found: Set[str] = set()
    unreadable_dirs: List[str] = []
    visited_dirs: Set[Tuple[int, int]] = set()
    try:
        root_st = input_dir.stat()
        visited_dirs.add((root_st.st_dev, root_st.st_ino))
    except OSError:
        return found, ["."]

    def _walk(cur: pathlib.Path, rel_prefix: str = "") -> None:
        try:
            cur_mode = stat.S_IMODE(cur.stat().st_mode)
            if cur != input_dir and (cur_mode & 0o555) == 0:
                unreadable_dirs.append(rel_prefix or ".")
                return
            entries = sorted(os.listdir(cur))
        except OSError:
            unreadable_dirs.append(rel_prefix or ".")
            return
        for name in entries:
            if name in (".DS_Store", "__MACOSX"):
                continue
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            if not rel_prefix and name in control_excluded:
                continue
            full = cur / name
            try:
                lst = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISLNK(lst.st_mode):
                if not full.exists() or not _is_within(full, input_dir):
                    found.add(rel)
                    continue
                if full.is_dir():
                    try:
                        dst = full.stat()
                        key = (dst.st_dev, dst.st_ino)
                        if key in visited_dirs:
                            continue
                        visited_dirs.add(key)
                    except OSError:
                        continue
                    _walk(full, rel)
                    continue
                found.add(rel)
            elif stat.S_ISDIR(lst.st_mode):
                key = (lst.st_dev, lst.st_ino)
                if key in visited_dirs:
                    continue
                visited_dirs.add(key)
                _walk(full, rel)
            elif stat.S_ISREG(lst.st_mode):
                found.add(rel)

    _walk(input_dir)
    return found, unreadable_dirs


def _type_matches(val: Any, expected_type: Optional[str], nullable: bool = False) -> bool:
    if val is None:
        return nullable or (expected_type is None)
    if not expected_type:
        return True
    et = str(expected_type).strip().lower()
    if et in ("array", "list"):
        return isinstance(val, list)
    if et in ("object", "dict", "map"):
        return isinstance(val, dict)
    if et in ("string", "str"):
        return isinstance(val, str)
    if et in ("integer", "int"):
        return isinstance(val, int) and not isinstance(val, bool)
    if et in ("number", "float"):
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if et in ("boolean", "bool"):
        return isinstance(val, bool)
    return True


def _contains_nested_placeholder(val: Any, depth: int = 0) -> bool:
    if depth > 4:
        return False
    if isinstance(val, str):
        return bool(_STRICT_PLACEHOLDER_RE.match(val.strip()))
    if isinstance(val, list):
        return any(_contains_nested_placeholder(x, depth + 1) for x in val[:20])
    if isinstance(val, dict):
        if len(val) == 1:
            only_k, only_v = next(iter(val.items()))
            if str(only_k).lower() in ("note", "ref", "see", "pointer") and isinstance(only_v, str) and (
                _STRICT_PLACEHOLDER_RE.match(only_v.strip()) or only_v.strip().endswith(".json")
            ):
                return True
        return any(_contains_nested_placeholder(v, depth + 1) for v in list(val.values())[:25])
    return False


def _has_placeholder(val: Any, field_name: str = "", require_non_empty: bool = False, nullable: bool = False) -> bool:
    if val is None:
        return not nullable
    if isinstance(val, str):
        s = val.strip()
        if not s or _STRICT_PLACEHOLDER_RE.match(s):
            return True
        if field_name.lower() in ("answers", "qa_answers", "search_results", "recovery_operations", "repair_actions", "summary") and s.endswith(".json"):
            return True
        return False
    if isinstance(val, list):
        if len(val) == 0:
            return require_non_empty
        return _contains_nested_placeholder(val)
    if isinstance(val, dict):
        if len(val) == 0:
            return require_non_empty
        return _contains_nested_placeholder(val)
    return False


def verify_output_bundle(
    output_dir: pathlib.Path,
    input_dir: Optional[pathlib.Path] = None,
    expected_contract_fields: Optional[List[str]] = None,
    expected_required_files: Optional[List[str]] = None,
    check_verification_file: bool = True,
) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []
    warnings: List[str] = []

    def add_gate(name: str, passed: bool, detail: str, issues: Optional[List[str]] = None) -> None:
        gates.append({"gate": name, "passed": passed, "detail": detail, "issues": issues or []})

    # Load immutable workorder_contract.json snapshot when present
    contract_snap: Dict[str, Any] = {}
    snap_path = output_dir / "workorder_contract.json"
    if snap_path.is_file():
        try:
            contract_snap = json.loads(snap_path.read_text(encoding="utf-8"))
        except Exception:
            contract_snap = {}

    required_files = [
        "result.json",
        "manifest.json",
        "metadata_catalog.json",
        "metadata_catalog.csv",
        "version_lineage.json",
        "exceptions_and_recovery.json",
        "archive_handover_card.json",
        "requirement_coverage.json",
        "search_results.json",
        "SHA256SUMS.txt",
        "directory_tree.txt",
        "operation_log.jsonl",
        "handover_report.md",
    ]
    missing_core = [f for f in required_files if not (output_dir / f).is_file()]
    req_files_check = expected_required_files if expected_required_files is not None else (contract_snap.get("required_output_files") or [])
    missing_extra = [
        f for f in req_files_check
        if (check_verification_file or f != "verification_report.json") and not (output_dir / f).exists()
    ]
    all_missing = missing_core + [f"workorder_required:{x}" for x in missing_extra]
    add_gate(
        "G1_required_artifacts_and_valid_json",
        len(all_missing) == 0,
        f"{len(required_files) - len(missing_core)}/{len(required_files)} core files, {len(req_files_check) - len(missing_extra)}/{len(req_files_check)} workorder files present",
        [f"Missing: {m}" for m in all_missing],
    )
    if missing_core:
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "warnings": warnings, "failed_gates": ["G1_required_artifacts_and_valid_json"], "gates": gates}

    try:
        result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))
        manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
        meta_cat = json.loads((output_dir / "metadata_catalog.json").read_text(encoding="utf-8"))
        lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
        exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
        req_cov = json.loads((output_dir / "requirement_coverage.json").read_text(encoding="utf-8"))
        search_doc = json.loads((output_dir / "search_results.json").read_text(encoding="utf-8"))
    except Exception as exc:
        gates[0]["passed"] = False
        gates[0]["issues"].append(f"JSON parse error: {exc}")
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "warnings": warnings, "failed_gates": ["G1_required_artifacts_and_valid_json"], "gates": gates}

    files = manifest.get("files", [])
    by_id = {f["file_id"]: f for f in files}
    acct = manifest.get("accounting", {})

    # G2: Independent File Conservation, Input Integrity & Disclosure Isolation
    g2_issues: List[str] = []
    accounted = acct.get("ingested", 0) + acct.get("deduplicated_alias", 0) + acct.get("quarantined", 0) + acct.get("skipped_with_reason", 0)
    if accounted != acct.get("total_discovered", -1) or len(files) != acct.get("total_discovered", -1):
        g2_issues.append(f"Conservation equation broken: accounted={accounted}, len(files)={len(files)}, total_discovered={acct.get('total_discovered')}")
    # Disclosure isolation check: explicitly prohibited confidential files must NEVER be materialized as raw payloads!
    for f in files:
        if f.get("disclosure_prohibited") is True and f.get("disposition") == "ingested" and f.get("target_rel_path"):
            g2_issues.append(f"DISCLOSURE_LEAK: restricted file '{f['source_rel_path']}' (disclosure_prohibited=true) materialized as raw payload at '{f['target_rel_path']}'!")
    if input_dir is not None and input_dir.is_dir():
        control_ex = set(manifest.get("control_files_excluded") or ["case.json", "task.md"])
        disk_paths, unreadable_dirs = _scan_input_paths(input_dir, control_ex)
        manifest_top_paths = {f["source_rel_path"] for f in files if not f.get("origin_archive")}
        missing_from_manifest = sorted(disk_paths - manifest_top_paths)
        if missing_from_manifest:
            g2_issues.append(f"Silent skip vs /input detected: {missing_from_manifest[:10]}")
        for ud in unreadable_dirs:
            if not any(e.get("path") == ud for e in exc_doc.get("exceptions", [])):
                g2_issues.append(f"Unreadable input dir '{ud}' missing from exceptions_and_recovery.json")
        for f in files:
            if not f.get("origin_archive") and f.get("readable") and f.get("source_sha256"):
                sp = input_dir / f["source_rel_path"]
                if sp.is_file():
                    try:
                        if _sha256_file(sp) != f["source_sha256"]:
                            g2_issues.append(f"Input source modified/mismatched vs manifest for '{f['source_rel_path']}'")
                    except OSError:
                        pass
    add_gate("G2_independent_file_conservation", len(g2_issues) == 0, f"accounted={accounted}/{len(files)} (independent_input_scan={input_dir is not None})", g2_issues)

    # G3: SHA-256 Completeness, Alias Pointer Integrity & Executed Operations Verification
    g3_issues: List[str] = []
    sums_map: Dict[str, str] = {}
    for ln in (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        parts = ln.split("  ", 1)
        if len(parts) != 2:
            g3_issues.append(f"Malformed SHA256SUMS line: {ln}")
            continue
        exp_h, rel = parts
        sums_map[rel] = exp_h
        fp = output_dir / rel
        if not fp.is_file():
            g3_issues.append(f"SHA256SUMS missing file: {rel}")
        else:
            act_h = _sha256_file(fp)
            if act_h != exp_h:
                g3_issues.append(f"SHA256 mismatch on disk for {rel}: expected={exp_h} actual={act_h}")

    verified_pointers = 0
    verified_ops = 0
    expected_sum_paths: Set[str] = set()
    for f in files:
        disp = f.get("disposition")
        trel = f.get("target_rel_path")
        if disp in ("ingested", "quarantined") and trel:
            expected_sum_paths.add(trel)
            tp = output_dir / trel
            if not tp.is_file():
                g3_issues.append(f"Materialized file missing: {trel}")
            elif f.get("source_sha256") and _sha256_file(tp) != f["source_sha256"]:
                g3_issues.append(f"Source/target SHA256 mismatch for {f['file_id']}: {trel}")
        elif disp == "deduplicated_alias" and trel:
            expected_sum_paths.add(trel)
            tp = output_dir / trel
            if not tp.is_file():
                g3_issues.append(f"Alias pointer missing: {trel}")
                continue
            actual_ptr_sha = _sha256_file(tp)
            if f.get("pointer_sha256") and actual_ptr_sha != f["pointer_sha256"]:
                g3_issues.append(f"Alias pointer tampered ({trel}): expected pointer_sha256={f['pointer_sha256']} actual={actual_ptr_sha}")
            try:
                ptr = json.loads(tp.read_text(encoding="utf-8"))
            except Exception as exc:
                g3_issues.append(f"Invalid JSON in alias pointer {trel}: {exc}")
                continue
            req_ptr_keys = ("alias_file_id", "source_sha256", "resolved_file_id", "resolved_payload_sha256")
            if any(not ptr.get(k) for k in req_ptr_keys):
                g3_issues.append(f"Alias pointer {trel} missing required fields {req_ptr_keys}")
                continue
            if ptr["source_sha256"] != f.get("source_sha256") or ptr["resolved_payload_sha256"] != f.get("source_sha256"):
                g3_issues.append(f"Alias pointer {trel} hash chain broken")
                continue
            rfid = ptr["resolved_file_id"]
            if rfid not in by_id or not by_id[rfid].get("target_rel_path"):
                g3_issues.append(f"Alias pointer {trel} resolved_file_id '{rfid}' missing materialized payload")
                continue
            payload_path = output_dir / by_id[rfid]["target_rel_path"]
            if not payload_path.is_file() or _sha256_file(payload_path) != ptr["resolved_payload_sha256"]:
                g3_issues.append(f"Alias pointer {trel} resolved payload hash mismatch at {payload_path}")
                continue
            verified_pointers += 1

    # Verify executed recovery/restore operations actually exist on disk with verified SHA-256!
    for op in manifest.get("executed_operations") or []:
        if not isinstance(op, dict):
            continue
        dst = op.get("destination_rel_path")
        if op.get("status") == "completed" and dst:
            dp = output_dir / dst
            if not dp.is_file():
                g3_issues.append(f"Executed operation {op.get('operation_id')} target missing on disk: {dst}")
            elif op.get("source_sha256") and _sha256_file(dp) != op["source_sha256"]:
                g3_issues.append(f"Executed operation {op.get('operation_id')} SHA256 mismatch at {dst}")
            else:
                verified_ops += 1
                expected_sum_paths.add(dst)

    missing_sums = sorted(expected_sum_paths - set(sums_map.keys()))
    if missing_sums:
        g3_issues.append(f"SHA256SUMS.txt missing materialized entries: {missing_sums[:10]}")
    add_gate("G3_sha256_alias_and_operations_integrity", len(g3_issues) == 0, f"Verified {len(sums_map)} checksummed files, {verified_pointers} alias pointers, {verified_ops} executed operations", g3_issues)

    # G4: Version DAG Acyclicity, Full Coverage & Joint Alias/Canonical Integrity
    g4_issues: List[str] = []
    known_ids = set(by_id.keys())
    lineage_docs = lineage.get("documents") if isinstance(lineage.get("documents"), list) else []
    if not isinstance(lineage.get("documents"), list):
        g4_issues.append("version_lineage.json missing 'documents' list")
    lineage_member_ids: Set[str] = set()
    adj: Dict[str, List[str]] = defaultdict(list)
    for doc in lineage_docs:
        dmembers = doc.get("members") or []
        for m in dmembers:
            if m.get("file_id"):
                lineage_member_ids.add(m["file_id"])
        if doc.get("fork_conflict") and doc.get("canonical_file_id") is not None:
            g4_issues.append(f"{doc['document_id']}: fork_conflict must NOT set a canonical_file_id")
        if dmembers and all(m.get("version_status") == "obsolete_no_replacement" for m in dmembers) and doc.get("canonical_file_id") is not None:
            g4_issues.append(f"{doc['document_id']}: obsolete_no_replacement must NOT set a canonical_file_id")
        has_valid_member = any(m.get("version_status") not in ("quarantined_or_unreadable", "obsolete_no_replacement") for m in dmembers)
        if has_valid_member and not doc.get("fork_conflict") and doc.get("canonical_file_id") is None:
            g4_issues.append(f"{doc['document_id']}: has valid non-obsolete members without fork_conflict yet canonical_file_id is null")
        m_status = {m["file_id"]: m.get("version_status") for m in dmembers if m.get("file_id")}
        for m in dmembers:
            sb = m.get("superseded_by")
            if sb and m.get("version_status") != "exact_duplicate_alias" and m_status.get(sb) == "exact_duplicate_alias":
                g4_issues.append(f"{doc['document_id']}: {m['file_id']} superseded_by exact_duplicate_alias {sb}")
        seen_edges = set()
        for e in doc.get("edges", []):
            u, v, rel = e.get("from_id"), e.get("to_id"), e.get("relation")
            if u not in known_ids or v not in known_ids:
                g4_issues.append(f"Edge references unknown file_id: {u}->{v}")
            sig = (u, v, rel)
            if sig in seen_edges:
                g4_issues.append(f"Duplicate edge in {doc['document_id']}: {sig}")
            seen_edges.add(sig)
            if rel in ("administratively_supersedes", "content_revision_of"):
                adj[u].append(v)
    if known_ids and lineage_member_ids != known_ids:
        g4_issues.append(f"version_lineage.json member coverage mismatch: missing={sorted(known_ids - lineage_member_ids)[:8]}")

    color: Dict[str, int] = {}

    def has_cycle(n: str) -> bool:
        color[n] = 1
        for nxt in adj.get(n, []):
            if color.get(nxt, 0) == 1 or (color.get(nxt, 0) == 0 and has_cycle(nxt)):
                return True
        color[n] = 2
        return False

    for nid in list(adj.keys()):
        if color.get(nid, 0) == 0 and has_cycle(nid):
            g4_issues.append(f"Cycle detected in supersedes graph involving {nid}")
    add_gate("G4_version_dag_and_canonical_integrity", len(g4_issues) == 0, f"Checked {len(lineage_docs)} logical documents covering {len(lineage_member_ids)}/{len(known_ids)} files", g4_issues)

    # G5: Metadata Provenance Integrity
    g5_issues: List[str] = []
    prov_count = 0
    for f in files:
        for k, v in (f.get("metadata") or {}).items():
            if isinstance(v, dict) and v.get("value") is not None:
                if not v.get("source_file") or not v.get("source_locator") or not v.get("method"):
                    g5_issues.append(f"Metadata {f['file_id']}.{k} missing provenance source_file/source_locator/method")
                else:
                    prov_count += 1
    add_gate("G5_metadata_provenance", len(g5_issues) == 0, f"{prov_count} populated fields verified with source_file + locator + method", g5_issues)

    # G6: Exception, Operation & Honest Status Verification (NO artificial review_completed blocker!)
    g6_issues: List[str] = []
    exc_list = exc_doc.get("exceptions", [])
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_list)
    has_fork = any(d.get("fork_conflict") for d in lineage_docs)
    has_unresolved_req = any(r.get("status") != "completed" for r in req_cov.get("requirements", []))
    unreadable_n = sum(1 for f in files if not f.get("readable"))
    if unreadable_n > 0 and not any(e.get("error_code") in ("ERR_PERMISSION_DENIED", "ERR_BROKEN_SYMLINK", "ERR_SYMLINK_OUTSIDE_SCOPE", "ERR_IO_READ") for e in exc_list):
        g6_issues.append("Unreadable files exist without matching exception records")
    res_status = result.get("status") if isinstance(result.get("status"), str) else req_cov.get("status")
    if (has_blocking or has_fork or has_unresolved_req) and res_status == "completed":
        g6_issues.append("Blocking exceptions, fork conflicts, or unresolved requirements exist yet status claims 'completed'")
    add_gate("G6_exception_and_status_honesty", len(g6_issues) == 0, f"exceptions={len(exc_list)}, unreadable={unreadable_n}, status={res_status}", g6_issues)

    # G7: Native Output Contract Conformance (Nullable-Aware, Closed-Schema-Aware, Zero Placeholders)
    g7_issues: List[str] = []
    expected_cid = contract_snap.get("case_id") or manifest.get("case_id")
    add_props_allowed = contract_snap.get("additional_properties_allowed", True)
    all_contract_props = set(contract_snap.get("output_contract_all_properties") or [])
    if add_props_allowed or "case_id" in all_contract_props or not all_contract_props:
        if not result.get("case_id"):
            g7_issues.append("result.json missing case_id")
        elif expected_cid and str(result.get("case_id")) != str(expected_cid):
            g7_issues.append(f"result.json case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")

    if not add_props_allowed and all_contract_props:
        extra_keys = sorted(set(result.keys()) - all_contract_props)
        if extra_keys:
            g7_issues.append(f"Closed schema (additionalProperties=false) violated by extra keys in result.json: {extra_keys}")

    if expected_contract_fields is not None:
        cf_list = expected_contract_fields
    elif contract_snap.get("output_contract_fields"):
        cf_list = [c["name"] for c in contract_snap["output_contract_fields"]]
    else:
        cf_list = req_cov.get("expected_contract_fields", [])
    cf_types = {c["name"]: c.get("expected_type") for c in (contract_snap.get("output_contract_fields") or [])}
    cf_types.update(req_cov.get("expected_contract_types") or {})
    cf_nullable = dict(contract_snap.get("output_contract_nullable") or {})

    expected_qids = contract_snap.get("query_ids") or []
    executed_qids = [sr.get("query_id") for sr in (search_doc.get("results") or []) if isinstance(sr, dict)]
    if expected_qids and not set(expected_qids).issubset(set(executed_qids)):
        g7_issues.append(f"search_results.json missing workorder queries: {sorted(set(expected_qids) - set(executed_qids))}")

    for cf in cf_list:
        if cf not in result:
            g7_issues.append(f"result.json missing output_contract field '{cf}'")
            continue
        is_nul = bool(cf_nullable.get(cf, False))
        req_ne = (cf.lower() in ("answers", "qa_answers", "search_results", "searches") and bool(expected_qids))
        if _has_placeholder(result[cf], field_name=cf, require_non_empty=req_ne, nullable=is_nul):
            g7_issues.append(f"result.json['{cf}'] contains placeholder, unexpected null, or pointer value")
        elif not _type_matches(result[cf], cf_types.get(cf), nullable=is_nul):
            g7_issues.append(f"result.json['{cf}'] violates expected contract type '{cf_types.get(cf)}'")
    for req in req_cov.get("requirements", []):
        if req.get("status") == "pending":
            g7_issues.append(f"Requirement {req.get('requirement_id')} ({req.get('operation')}) still pending")
    add_gate("G7_native_contract_and_zero_placeholder", len(g7_issues) == 0, f"Checked {len(cf_list)} contract fields and {len(req_cov.get('requirements', []))} requirements (closed_schema={not add_props_allowed})", g7_issues)

    # G8: Operation Log, CSV Catalog Completeness & Handover Report Consistency
    g8_issues: List[str] = []
    log_lines = [ln for ln in (output_dir / "operation_log.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    for idx_l, ln in enumerate(log_lines, 1):
        try:
            json.loads(ln)
        except Exception as exc:
            g8_issues.append(f"Invalid JSONL at operation_log.jsonl:L{idx_l}: {exc}")
    if not log_lines:
        g8_issues.append("operation_log.jsonl is empty")
    try:
        with (output_dir / "metadata_catalog.csv").open("r", encoding="utf-8", newline="") as cfh:
            csv_rows = list(csv.DictReader(cfh))
        csv_ids = {row.get("file_id") for row in csv_rows if row.get("file_id")}
        if len(csv_rows) != len(files) or csv_ids != known_ids:
            g8_issues.append(f"metadata_catalog.csv mismatch: csv_rows={len(csv_rows)} vs manifest_files={len(files)}")
    except Exception as exc:
        g8_issues.append(f"Failed parsing metadata_catalog.csv: {exc}")
    if len(meta_cat.get("records", [])) != len(files):
        g8_issues.append("metadata_catalog.json record count mismatch with manifest")
    report_txt = (output_dir / "handover_report.md").read_text(encoding="utf-8")
    if len(report_txt.strip()) < 100:
        g8_issues.append("handover_report.md is unexpectedly short")
    add_gate("G8_audit_log_csv_and_handover_completeness", len(g8_issues) == 0, f"{len(log_lines)} log events, {len(files)} CSV rows, handover report present", g8_issues)

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "warnings": warnings,
        "failed_gates": [g["gate"] for g in gates if not g["passed"]],
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent 8-Gate verifier for research-library-steward v3.0")
    ap.add_argument("--output-dir", default=".", help="Directory containing output artifacts")
    ap.add_argument("--input-dir", default=None, help="Optional original /input directory for independent conservation check")
    args = ap.parse_args()

    out = pathlib.Path(args.output_dir)
    inp = pathlib.Path(args.input_dir) if args.input_dir else None
    report = verify_output_bundle(out, inp)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
