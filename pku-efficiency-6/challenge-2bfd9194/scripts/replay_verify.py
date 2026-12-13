#!/usr/bin/env python3
"""Standalone third-party replay & integrity verifier for research-library-steward.

Can be executed independently by any reviewer inside /app/output:
    python3 replay_verify.py --output-dir .
Verifies file conservation, SHA256SUMS integrity, alias pointers, version DAG
acyclicity, metadata provenance, exception accounting, and result.json contract.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
from collections import defaultdict
from typing import Any, Dict, List, Set, Tuple


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def verify_output_bundle(output_dir: pathlib.Path) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []

    def record_gate(name: str, passed: bool, detail: str, issues: List[str] | None = None) -> None:
        gates.append({
            "gate": name,
            "passed": passed,
            "detail": detail,
            "issues": issues or [],
        })

    # Gate 1: Required artifacts exist and parse cleanly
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
        "operation_log.jsonl",
    ]
    missing_art = [f for f in required_artifacts if not (output_dir / f).is_file()]
    record_gate(
        "G1_required_artifacts",
        len(missing_art) == 0,
        f"{len(required_artifacts) - len(missing_art)}/{len(required_artifacts)} required artifacts present",
        [f"Missing artifact: {m}" for m in missing_art],
    )
    if missing_art:
        return {"overall_pass": False, "gates": gates}

    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    exceptions = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    files = manifest.get("files", [])
    acct = manifest.get("accounting", {})

    # Gate 2: 100% File Conservation (ZERO silent skipping)
    disp_counts: Dict[str, int] = defaultdict(int)
    for f in files:
        disp_counts[f.get("disposition", "unknown")] += 1
    accounted = (
        disp_counts["ingested"]
        + disp_counts["deduplicated_alias"]
        + disp_counts["quarantined"]
        + disp_counts["skipped_with_reason"]
    )
    total_disc = acct.get("total_discovered", len(files))
    g2_issues: List[str] = []
    if accounted != total_disc or total_disc != len(files):
        g2_issues.append(f"Conservation mismatch: total_discovered={total_disc}, len(files)={len(files)}, accounted={accounted}")
    for f in files:
        if f.get("disposition") == "skipped_with_reason" and not f.get("source_rel_path"):
            g2_issues.append(f"Skipped entry missing source path: {f.get('file_id')}")
    record_gate(
        "G2_file_conservation_zero_silent_drop",
        len(g2_issues) == 0,
        f"accounted={accounted}/{total_disc} (ingested={disp_counts['ingested']}, alias={disp_counts['deduplicated_alias']}, quarantined={disp_counts['quarantined']}, skipped={disp_counts['skipped_with_reason']})",
        g2_issues,
    )

    # Gate 3: Independent SHA-256 re-verification of EVERY materialized file & SHA256SUMS.txt
    g3_issues: List[str] = []
    checked_hashes = 0
    for line in (output_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            g3_issues.append(f"Malformed SHA256SUMS line: {line}")
            continue
        expected_hash, rel = parts
        fpath = output_dir / rel
        if not fpath.is_file():
            g3_issues.append(f"SHA256SUMS target missing: {rel}")
            continue
        actual_hash = _sha256_file(fpath)
        checked_hashes += 1
        if actual_hash != expected_hash:
            g3_issues.append(f"Hash mismatch for {rel}: expected={expected_hash} actual={actual_hash}")

    for f in files:
        if f.get("disposition") in ("ingested", "quarantined") and f.get("target_rel_path"):
            tpath = output_dir / f["target_rel_path"]
            if not tpath.is_file():
                g3_issues.append(f"Manifest target missing: {f['target_rel_path']}")
            else:
                actual = _sha256_file(tpath)
                if f.get("source_sha256") and actual != f["source_sha256"]:
                    g3_issues.append(f"Manifest source/target hash mismatch for {f['file_id']}: {f['target_rel_path']}")
        elif f.get("disposition") == "deduplicated_alias" and f.get("target_rel_path"):
            tpath = output_dir / f["target_rel_path"]
            if not tpath.is_file():
                g3_issues.append(f"Alias pointer file missing: {f['target_rel_path']}")

    record_gate(
        "G3_sha256_integrity_and_materialization",
        len(g3_issues) == 0,
        f"Verified {checked_hashes} checksummed files against disk",
        g3_issues,
    )

    # Gate 4: Version Lineage DAG acyclicity & reference validity
    g4_issues: List[str] = []
    known_ids = {f["file_id"] for f in files}
    adj: Dict[str, List[str]] = defaultdict(list)
    for fam in lineage.get("families", []):
        for edge in fam.get("edges", []):
            u, v = edge.get("from_id"), edge.get("to_id")
            if u not in known_ids or v not in known_ids:
                g4_issues.append(f"Edge references unknown file_id: {u} -> {v}")
            if edge.get("relation") == "supersedes":
                adj[u].append(v)

    # Cycle detection via 3-color DFS on supersedes edges
    color: Dict[str, int] = {}

    def has_cycle(node: str) -> bool:
        color[node] = 1
        for nxt in adj.get(node, []):
            c = color.get(nxt, 0)
            if c == 1:
                return True
            if c == 0 and has_cycle(nxt):
                return True
        color[node] = 2
        return False

    for nid in list(adj.keys()):
        if color.get(nid, 0) == 0 and has_cycle(nid):
            g4_issues.append(f"Cycle detected in supersedes graph involving {nid}")

    record_gate(
        "G4_version_dag_acyclicity",
        len(g4_issues) == 0,
        f"Checked {len(lineage.get('families', []))} document families",
        g4_issues,
    )

    # Gate 5: Metadata provenance check (no non-null metadata value without provenance)
    g5_issues: List[str] = []
    populated_with_prov = 0
    for f in files:
        meta = f.get("metadata") or {}
        for k, v in meta.items():
            if isinstance(v, dict) and v.get("value") is not None:
                if not v.get("source_file") or not v.get("method"):
                    g5_issues.append(f"Metadata field {f['file_id']}.{k} has value without provenance source_file/method")
                else:
                    populated_with_prov += 1
    record_gate(
        "G5_metadata_provenance",
        len(g5_issues) == 0,
        f"{populated_with_prov} populated metadata fields carry explicit source_file & extraction method",
        g5_issues,
    )

    # Gate 6: Exception honesty check (never claim completed if error/critical unresolved)
    g6_issues: List[str] = []
    exc_list = exceptions.get("exceptions", [])
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_list)
    has_fork = any(fam.get("fork_conflict") for fam in lineage.get("families", []))
    if (has_blocking or has_fork) and result.get("status") == "completed" and not result.get("uncertainty"):
        g6_issues.append("Blocking exceptions or fork conflicts exist, yet result.json claims 'completed' with empty uncertainty.")
    unreadable_count = sum(1 for f in files if not f.get("readable"))
    if unreadable_count > 0 and not any(e.get("error_code") in ("ERR_PERMISSION_DENIED", "ERR_BROKEN_SYMLINK", "ERR_IO_READ") for e in exc_list):
        g6_issues.append("Unreadable files exist in manifest without corresponding exception records.")
    record_gate(
        "G6_exception_honesty",
        len(g6_issues) == 0,
        f"exceptions={len(exc_list)}, unreadable={unreadable_count}, status={result.get('status')}",
        g6_issues,
    )

    # Gate 7: Result contract & case_id validity
    g7_issues: List[str] = []
    if not result.get("case_id"):
        g7_issues.append("result.json missing non-empty case_id")
    if result.get("status") not in ("completed", "partial", "failed"):
        g7_issues.append(f"Unexpected result.json status: {result.get('status')}")
    for req_k in ("summary", "artifacts", "sources", "uncertainty", "change_records"):
        if req_k not in result:
            g7_issues.append(f"result.json missing standard key '{req_k}'")
    record_gate(
        "G7_result_contract_conformance",
        len(g7_issues) == 0,
        f"case_id={result.get('case_id')}, status={result.get('status')}",
        g7_issues,
    )

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Independent replay & integrity verifier for research-library-steward outputs")
    ap.add_argument("--output-dir", default=".", help="Path to output directory containing result.json and manifest.json")
    args = ap.parse_args()

    report = verify_output_bundle(pathlib.Path(args.output_dir))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
