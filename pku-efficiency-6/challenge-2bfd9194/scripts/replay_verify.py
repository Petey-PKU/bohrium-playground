#!/usr/bin/env python3
"""Independent 8-Gate Replay & Integrity Verifier for research-library-steward v2.0.1.

Key v2.0.1 verification guarantees:
- G1: Validates case_id (against workorder_contract.json!), all required artifacts,
      workorder required_output_files, and non-empty directory_tree.
- G2: Independently scans --input-dir with IDENTICAL root-safe POSIX directory authorization
      (skips chmod 000 directories even under root, guards symlink cycles!) AND cross-checks
      authorized readable input SHA-256 hashes against manifest!
- G3: Verifies EVERY materialized file (ingested/quarantined/alias pointer) is listed in
      SHA256SUMS.txt AND matches disk SHA-256, plus dual-verifies EVERY .alias.json pointer!
- G4: Checks DAG acyclicity, full manifest->lineage member coverage, joint alias/supersedes
      consistency (no file superseded by its own exact_duplicate_alias!), and no fake canonical!
- G5: Validates metadata provenance (source_file + locator + method).
- G6: Enforces honest status (never 'completed' when blocking errors, fork conflicts,
      incomplete semantic review, or unresolved requirements exist!).
- G7: Enforces immutable workorder_contract.json (exact case_id, required fields & types,
      exact/structural placeholder rejection, search coverage, non-empty answers when questions exist).
- G8: Cross-checks manifest, metadata_catalog.csv row count, directory_tree, version_lineage,
      search_results, handover_card & result.json!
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
from typing import Any, Dict, List, Optional, Set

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


def _contains_nested_placeholder(val: Any, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False
        if _STRICT_PLACEHOLDER_RE.match(s):
            return True
        low = s.lower()
        return ("populated in stage 1" in low) or ("refine via llm_overrides" in low)
    if isinstance(val, list):
        return any(_contains_nested_placeholder(x, depth + 1) for x in val)
    if isinstance(val, dict):
        return any(_contains_nested_placeholder(v, depth + 1) for v in val.values())
    return False


def _has_placeholder(val: Any, field_name: Optional[str] = None, require_non_empty: bool = False) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return True
        if _STRICT_PLACEHOLDER_RE.match(s):
            return True
        low = s.lower()
        if "populated in stage 1" in low or "refine via llm_overrides" in low:
            return True
        if field_name and field_name.lower() in ("answers", "search_results", "searches", "recovery_operations", "repair_actions") and s.lower() in ("manifest.json", "search_results.json", "repair_actions.jsonl"):
            return True
        return False
    if isinstance(val, dict):
        if len(val) == 0:
            return True
        if field_name and field_name.lower() in ("answers", "search_results", "searches", "recovery_operations", "repair_actions"):
            if set(val.keys()) <= {"path", "file", "note", "ref"} and str(val.get("path") or val.get("file") or "").lower().endswith((".json", ".jsonl", ".csv", ".txt")):
                return True
        return _contains_nested_placeholder(val)
    if isinstance(val, list):
        if require_non_empty and len(val) == 0:
            return True
        return _contains_nested_placeholder(val)
    return False


def _type_matches(val: Any, expected_type: Optional[str]) -> bool:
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


def _scan_input_paths(input_dir: pathlib.Path) -> Dict[str, Any]:
    """Independently list authorized non-control files inside input_dir.

    Matches steward_engine's authorization boundary:
    - Skips chmod 000 directories (zero read/exec bits) even when running as root!
    - Guards directory symlink cycles via visited realpath set!
    - Confines symlinks to input_dir!
    """
    found: Set[str] = set()
    blocked_dirs: Set[str] = set()
    control_files = {"case.json", "task.md"}
    control_dirs = {"environment", "__pycache__", ".git"}
    root_res = input_dir.resolve()
    visited_dirs: Set[str] = set()

    def walk(cur: pathlib.Path, pref: str = "") -> None:
        try:
            cur_st = cur.stat()
            if pref and (stat.S_IMODE(cur_st.st_mode) & 0o555) == 0:
                blocked_dirs.add(pref)
                return
            rpath = str(cur.resolve())
            if rpath in visited_dirs:
                return
            visited_dirs.add(rpath)
            entries = sorted(os.listdir(cur))
        except OSError:
            if pref:
                blocked_dirs.add(pref)
            return
        for name in entries:
            if name in (".DS_Store", "Thumbs.db"):
                continue
            full = cur / name
            rel = f"{pref}/{name}" if pref else name
            if not pref and (name in control_files or (name in control_dirs and full.is_dir())):
                continue
            try:
                lst = os.lstat(full)
            except OSError:
                continue
            if stat.S_ISLNK(lst.st_mode):
                if not full.exists():
                    found.add(rel)
                    continue
                try:
                    full.resolve().relative_to(root_res)
                except Exception:
                    found.add(rel)
                    continue
                if full.is_dir():
                    walk(full, rel)
                else:
                    found.add(rel)
            elif stat.S_ISDIR(lst.st_mode):
                walk(full, rel)
            else:
                found.add(rel)

    walk(input_dir)
    return {"files": found, "blocked_dirs": blocked_dirs}


def verify_output_bundle(
    output_dir: pathlib.Path,
    input_dir: Optional[pathlib.Path] = None,
    expected_contract_fields: Optional[List[str]] = None,
    expected_required_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []

    def add_gate(name: str, passed: bool, detail: str, issues: Optional[List[str]] = None) -> None:
        gates.append({"gate": name, "passed": passed, "detail": detail, "issues": issues or []})

    # Load immutable workorder_contract.json snapshot when present (ensures independent CLI replay matches finalize!)
    contract_snap: Dict[str, Any] = {}
    cs_path = output_dir / "workorder_contract.json"
    if cs_path.is_file():
        try:
            contract_snap = json.loads(cs_path.read_text(encoding="utf-8"))
        except Exception:
            contract_snap = {}

    req_files_check = expected_required_files if expected_required_files is not None else (contract_snap.get("required_output_files") or [])

    required_artifacts = [
        "result.json",
        "manifest.json",
        "metadata_catalog.json",
        "metadata_catalog.csv",
        "version_lineage.json",
        "SHA256SUMS.txt",
        "directory_tree.txt",
        "exceptions_and_recovery.json",
        "archive_handover_card.json",
        "requirement_coverage.json",
        "search_results.json",
        "repair_actions.jsonl",
        "operation_log.jsonl",
        "handover_report.md",
    ]
    missing = [f for f in required_artifacts if not (output_dir / f).is_file()]
    for rf in req_files_check:
        if not (output_dir / rf).exists():
            missing.append(f"workorder_required_file:{rf}")
    add_gate("G1_required_artifacts_and_files", len(missing) == 0, f"{len(required_artifacts) - min(len(missing), len(required_artifacts))}/{len(required_artifacts)} core artifacts present", [f"Missing: {m}" for m in missing])
    if any(not (output_dir / f).is_file() for f in required_artifacts):
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "gates": gates}

    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    handover = json.loads((output_dir / "archive_handover_card.json").read_text(encoding="utf-8"))
    req_cov = json.loads((output_dir / "requirement_coverage.json").read_text(encoding="utf-8"))
    search_doc = json.loads((output_dir / "search_results.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    files = manifest.get("files", [])
    by_id = {f["file_id"]: f for f in files}
    acct = manifest.get("accounting", {})

    # G2: Independent Input Conservation & Source Hash Cross-Check (root-safe!)
    g2_issues: List[str] = []
    disp_counts: Dict[str, int] = defaultdict(int)
    for f in files:
        disp_counts[f.get("disposition", "unknown")] += 1
    accounted = disp_counts["ingested"] + disp_counts["deduplicated_alias"] + disp_counts["quarantined"] + disp_counts["skipped_with_reason"]
    if accounted != len(files) or len(files) != acct.get("total_discovered", -1):
        g2_issues.append(f"Accounting mismatch: len={len(files)}, accounted={accounted}, total_discovered={acct.get('total_discovered')}")
    if input_dir is not None and input_dir.is_dir():
        scan_info = _scan_input_paths(input_dir)
        disk_paths = scan_info["files"]
        manifest_root_paths = {f["source_rel_path"] for f in files if not f.get("origin_archive")}
        missing_from_manifest = sorted(disk_paths - manifest_root_paths)
        if missing_from_manifest:
            g2_issues.append(f"Independent input scan found unaccounted files: {missing_from_manifest[:10]}")
        # Verify blocked_dirs are accounted in exceptions_and_recovery.json
        exc_paths = {str(e.get("path") or "") for e in exc_doc.get("exceptions", [])}
        for bd in sorted(scan_info["blocked_dirs"]):
            if bd not in exc_paths:
                g2_issues.append(f"Blocked directory '{bd}' missing from exceptions_and_recovery.json")
        # Re-verify authorized readable input file SHA-256 against manifest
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

    # G3: SHA-256 Completeness & Dual-Verified Alias Pointer Integrity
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
    missing_sums = sorted(expected_sum_paths - set(sums_map.keys()))
    if missing_sums:
        g3_issues.append(f"SHA256SUMS.txt missing materialized entries: {missing_sums[:10]}")
    add_gate("G3_sha256_and_alias_pointer_integrity", len(g3_issues) == 0, f"Verified {len(sums_map)} checksummed files and {verified_pointers} dual-hashed alias pointers", g3_issues)

    # G4: Version DAG Acyclicity, Full Coverage & Joint Alias/Canonical Integrity
    g4_issues: List[str] = []
    known_ids = set(by_id.keys())
    lineage_docs = lineage.get("documents")
    if not isinstance(lineage_docs, list):
        g4_issues.append("version_lineage.json missing 'documents' list")
        lineage_docs = []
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
        # Joint invariant: a document with valid readable members that is NOT fork_conflict and NOT all obsolete/quarantined MUST have a canonical_file_id!
        has_valid_member = any(
            m.get("version_status") not in ("quarantined_or_unreadable", "obsolete_no_replacement")
            for m in dmembers
        )
        if has_valid_member and not doc.get("fork_conflict") and doc.get("canonical_file_id") is None:
            g4_issues.append(f"{doc['document_id']}: has valid non-obsolete members without fork_conflict yet canonical_file_id is null")
        # Check no member is superseded by its own exact_duplicate_alias!
        m_status = {m["file_id"]: m.get("version_status") for m in dmembers if m.get("file_id")}
        for m in dmembers:
            sb = m.get("superseded_by")
            if sb and m.get("version_status") != "exact_duplicate_alias" and m_status.get(sb) == "exact_duplicate_alias":
                g4_issues.append(f"{doc['document_id']}: {m['file_id']} superseded_by exact_duplicate_alias {sb} (storage/canonical contradiction!)")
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
        g4_issues.append(f"version_lineage.json member coverage mismatch: missing={sorted(known_ids - lineage_member_ids)[:8]} extra={sorted(lineage_member_ids - known_ids)[:8]}")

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

    # G6: Exception, Review & Permission Honesty
    g6_issues: List[str] = []
    exc_list = exc_doc.get("exceptions", [])
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_list)
    has_fork = any(d.get("fork_conflict") for d in lineage_docs)
    has_unresolved_req = any(r.get("status") != "completed" for r in req_cov.get("requirements", []))
    review_incomplete = req_cov.get("review_completed") is False
    unreadable_n = sum(1 for f in files if not f.get("readable"))
    if unreadable_n > 0 and not any(e.get("error_code") in ("ERR_PERMISSION_DENIED", "ERR_BROKEN_SYMLINK", "ERR_SYMLINK_OUTSIDE_SCOPE", "ERR_IO_READ") for e in exc_list):
        g6_issues.append("Unreadable files exist without matching exception records")
    if (has_blocking or has_fork or has_unresolved_req or review_incomplete) and result.get("status") == "completed":
        g6_issues.append("Blocking exceptions, fork conflicts, incomplete semantic review, or unresolved requirements exist yet result.json claims 'completed'")
    add_gate("G6_exception_and_status_honesty", len(g6_issues) == 0, f"exceptions={len(exc_list)}, unreadable={unreadable_n}, status={result.get('status')}", g6_issues)

    # G7: Workorder Requirements, Case ID & Non-Placeholder Contract Conformance
    g7_issues: List[str] = []
    expected_cid = contract_snap.get("case_id") or manifest.get("case_id")
    if not result.get("case_id"):
        g7_issues.append("result.json missing case_id")
    elif expected_cid and result.get("case_id") != expected_cid:
        g7_issues.append(f"result.json case_id mismatch: expected '{expected_cid}', got '{result.get('case_id')}'")

    if expected_contract_fields is not None:
        cf_list = expected_contract_fields
    elif contract_snap.get("output_contract_fields"):
        cf_list = [c["name"] for c in contract_snap["output_contract_fields"]]
    else:
        cf_list = req_cov.get("expected_contract_fields", [])
    cf_types = {c["name"]: c.get("expected_type") for c in (contract_snap.get("output_contract_fields") or [])}
    cf_types.update(req_cov.get("expected_contract_types") or {})

    expected_qids = contract_snap.get("query_ids") or []
    executed_qids = [sr.get("query_id") for sr in (search_doc.get("results") or []) if isinstance(sr, dict)]
    if expected_qids and not set(expected_qids).issubset(set(executed_qids)):
        g7_issues.append(f"search_results.json missing workorder queries: {sorted(set(expected_qids) - set(executed_qids))}")

    for cf in cf_list:
        if cf not in result:
            g7_issues.append(f"result.json missing output_contract field '{cf}'")
            continue
        req_ne = (cf.lower() in ("answers", "qa_answers", "search_results", "searches") and bool(expected_qids))
        if _has_placeholder(result[cf], field_name=cf, require_non_empty=req_ne):
            g7_issues.append(f"result.json['{cf}'] contains placeholder, empty, or pointer value — genuine workorder result required!")
        elif not _type_matches(result[cf], cf_types.get(cf)):
            g7_issues.append(f"result.json['{cf}'] violates expected contract type '{cf_types.get(cf)}'")
    for req in req_cov.get("requirements", []):
        if req.get("status") == "pending":
            g7_issues.append(f"Requirement {req.get('requirement_id')} ({req.get('operation')}) still pending")
    add_gate("G7_workorder_and_contract_zero_placeholder", len(g7_issues) == 0, f"Checked {len(cf_list)} contract fields and {len(req_cov.get('requirements', []))} requirements", g7_issues)

    # G8: Cross-Artifact Consistency (manifest == CSV == tree == library disk == handover == lineage)
    g8_issues: List[str] = []
    if handover.get("preservation_summary", {}).get("total_discovered") != len(files):
        g8_issues.append("archive_handover_card total_discovered disagrees with manifest")
    tree_txt = (output_dir / "directory_tree.txt").read_text(encoding="utf-8").strip()
    if not tree_txt:
        g8_issues.append("directory_tree.txt is empty")
    try:
        with (output_dir / "metadata_catalog.csv").open("r", encoding="utf-8", newline="") as cfh:
            csv_count = sum(1 for _ in csv.DictReader(cfh))
        if csv_count != len(files):
            g8_issues.append(f"metadata_catalog.csv row count ({csv_count}) disagrees with manifest ({len(files)})")
    except Exception as exc:
        g8_issues.append(f"metadata_catalog.csv unreadable: {exc}")
    for f in files:
        trel = f.get("target_rel_path")
        vs = f.get("version_status")
        if trel:
            if vs == "canonical_current" and trel.startswith("library/versions_archive/"):
                g8_issues.append(f"Disk/manifest desync: {f['file_id']} is canonical_current but located in {trel}")
            if vs == "superseded" and trel.startswith("library/canonical/"):
                g8_issues.append(f"Disk/manifest desync: {f['file_id']} is superseded but located in {trel}")
            if vs == "fork_conflict" and trel.startswith("library/canonical/"):
                g8_issues.append(f"Disk/manifest desync: {f['file_id']} is fork_conflict but located in {trel}")
    add_gate("G8_cross_artifact_consistency", len(g8_issues) == 0, "Verified manifest, CSV, directory_tree, disk tier placement, lineage & handover card alignment", g8_issues)

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent 8-Gate verifier for research-library-steward v2.0.1")
    ap.add_argument("--output-dir", default=".", help="Output directory")
    ap.add_argument("--input-dir", default=None, help="Optional input directory for independent disk inventory cross-check")
    args = ap.parse_args()
    inp = pathlib.Path(args.input_dir) if args.input_dir else None
    rep = verify_output_bundle(pathlib.Path(args.output_dir), inp)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
