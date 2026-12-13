#!/usr/bin/env python3
"""Stage-3 override merger, report generator & 7-Gate deterministic verifier for challenge-2bfd9194."""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib_common import append_jsonl, utc_now_iso, write_json  # noqa: E402
from replay_verify import verify_output_bundle  # noqa: E402
from steward_engine import write_metadata_catalog_csv  # noqa: E402


def apply_overrides_and_finalize(
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    overrides_path: pathlib.Path | None = None,
) -> Dict[str, Any]:
    op_log = output_dir / "operation_log.jsonl"
    state = json.loads((work_dir / "steward_state.json").read_text(encoding="utf-8"))
    manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    meta_cat = json.loads((output_dir / "metadata_catalog.json").read_text(encoding="utf-8"))
    lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    overrides: Dict[str, Any] = {}
    if overrides_path and overrides_path.is_file():
        overrides = json.loads(overrides_path.read_text(encoding="utf-8"))
        append_jsonl(op_log, {"event": "applying_llm_overrides", "path": str(overrides_path)})

    files_by_id = {f["file_id"]: f for f in manifest["files"]}

    # 1. Apply provenance-grounded metadata overrides
    meta_ovr = overrides.get("metadata_overrides") or {}
    applied_meta_count = 0
    for fid, fields_dict in meta_ovr.items():
        if fid not in files_by_id or not isinstance(fields_dict, dict):
            continue
        target_meta = files_by_id[fid].setdefault("metadata", {})
        for k, v in fields_dict.items():
            if isinstance(v, dict) and v.get("value") is not None:
                entry = {
                    "value": v["value"],
                    "source_file": v.get("source_file") or files_by_id[fid]["source_rel_path"],
                    "source_locator": v.get("source_locator") or "llm_source_review",
                    "method": v.get("method") or "llm_verified_from_source",
                    "confidence": v.get("confidence") or "high",
                }
                target_meta[k] = entry
                applied_meta_count += 1

    # 2. Apply verified version overrides (e.g. from complex natural-language admin notes)
    ver_ovr = overrides.get("version_overrides") or []
    applied_ver_count = 0
    for item in ver_ovr:
        if not isinstance(item, dict):
            continue
        newer = item.get("newer_file_id")
        older = item.get("older_file_id")
        rel = item.get("relation") or "supersedes"
        reason = item.get("reason") or "llm_verified_admin_note"
        if newer in files_by_id and older in files_by_id and newer != older:
            files_by_id[older]["version_status"] = "superseded" if rel == "supersedes" else rel
            files_by_id[older]["superseded_by"] = newer
            files_by_id[older]["canonical_file_id"] = newer
            files_by_id[newer]["version_status"] = "canonical_current"
            files_by_id[newer]["superseded_by"] = None
            files_by_id[newer]["canonical_file_id"] = newer
            # Update matching family in lineage
            for fam in lineage.get("families", []):
                fids_in_fam = {m["file_id"] for m in fam.get("members", [])}
                if newer in fids_in_fam or older in fids_in_fam:
                    fam["fork_conflict"] = False
                    fam["canonical_file_id"] = newer
                    fam["canonical_path"] = files_by_id[newer]["source_rel_path"]
                    fam.setdefault("edges", []).append({
                        "from_id": newer,
                        "to_id": older,
                        "relation": rel,
                        "signals": [f"P1_llm_verified:{reason}"],
                    })
                    for m in fam["members"]:
                        if m["file_id"] == older:
                            m["version_status"] = files_by_id[older]["version_status"]
                            m["superseded_by"] = newer
                        elif m["file_id"] == newer:
                            m["version_status"] = "canonical_current"
                            m["superseded_by"] = None
                    break
            applied_ver_count += 1

    # Rewrite updated manifest, metadata_catalog, CSV, and version_lineage
    manifest["finalized_at"] = utc_now_iso()
    write_json(output_dir / "manifest.json", manifest)

    meta_cat["generated_at"] = utc_now_iso()
    meta_cat["records"] = [
        {"file_id": f["file_id"], "source_rel_path": f["source_rel_path"], "metadata": f["metadata"]}
        for f in manifest["files"]
    ]
    write_json(output_dir / "metadata_catalog.json", meta_cat)

    csv_rows: List[Dict[str, Any]] = []
    for f in manifest["files"]:
        mf = f.get("metadata") or {}
        def _val(k: str) -> str:
            v = mf.get(k)
            return str(v.get("value")) if isinstance(v, dict) and v.get("value") is not None else ""
        def _src(k: str) -> str:
            v = mf.get(k)
            if isinstance(v, dict) and v.get("source_file"):
                return f"{v['source_file']}@{v.get('source_locator', '')}"
            return ""
        csv_rows.append({
            "file_id": f["file_id"],
            "source_rel_path": f["source_rel_path"],
            "target_rel_path": f.get("target_rel_path") or "",
            "disposition": f["disposition"],
            "detected_kind": (f.get("sniff") or {}).get("detected_kind", ""),
            "size_bytes": f["size_bytes"],
            "permissions_octal": f["permissions_octal"],
            "sha256": f.get("source_sha256") or "",
            "family_id": f["family_id"],
            "version_status": f["version_status"],
            "superseded_by": f.get("superseded_by") or "",
            "doc_type": _val("doc_type"),
            "title": _val("title"),
            "title_source": _src("title"),
            "authors": _val("authors"),
            "authors_source": _src("authors"),
            "year": _val("year"),
            "document_date": _val("document_date"),
            "doi": _val("doi"),
            "project_id": _val("project_id"),
            "internal_version": _val("internal_version"),
            "access_scope": _val("access_scope"),
            "retention_policy": _val("retention_policy"),
        })
    write_metadata_catalog_csv(output_dir / "metadata_catalog.csv", csv_rows)
    write_json(output_dir / "version_lineage.json", lineage)

    # 3. Merge contract field overrides & uncertainty notes into final result.json
    for k, v in (overrides.get("contract_field_overrides") or {}).items():
        result[k] = v

    extra_unc = overrides.get("uncertainty_notes") or []
    if extra_unc:
        result.setdefault("uncertainty", []).extend(extra_unc)
    if overrides.get("additional_findings"):
        result["additional_findings"] = overrides["additional_findings"]

    # Check every contract field declared in case.json
    contract_fields = (state.get("contract") or {}).get("output_contract_fields") or []
    missing_contract_fields = [cf for cf in contract_fields if cf not in result]

    # Honest status determination
    exc_list = exc_doc.get("exceptions", [])
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_list)
    has_fork = any(fam.get("fork_conflict") for fam in lineage.get("families", []))
    result["status"] = "partial" if (has_blocking or has_fork or missing_contract_fields) else "completed"
    result["stage"] = "stage3_finalized_and_verified"
    result["finalized_at"] = utc_now_iso()
    result["llm_overrides_applied"] = {
        "metadata_fields_updated": applied_meta_count,
        "version_edges_updated": applied_ver_count,
    }
    result["artifacts"]["handover_report"] = "handover_report.md"
    result["artifacts"]["verification_report"] = "verification_report.json"

    # Generate concise human-readable handover_report.md
    _write_handover_report(output_dir / "handover_report.md", manifest, lineage, exc_doc, result)
    write_json(output_dir / "result.json", result)

    # Run independent 7-Gate Verifier
    vreport = verify_output_bundle(output_dir)
    if missing_contract_fields:
        vreport["overall_pass"] = False
        vreport["gates"].append({
            "gate": "G8_case_json_output_contract_fields",
            "passed": False,
            "detail": f"Missing {len(missing_contract_fields)} case.json output_contract fields",
            "issues": [f"Missing contract field in result.json: {cf}" for cf in missing_contract_fields],
        })
        vreport["total_gates"] = len(vreport["gates"])
    else:
        vreport["gates"].append({
            "gate": "G8_case_json_output_contract_fields",
            "passed": True,
            "detail": f"All {len(contract_fields)} declared output_contract fields present",
            "issues": [],
        })
        vreport["passed_gates"] = sum(1 for g in vreport["gates"] if g["passed"])
        vreport["total_gates"] = len(vreport["gates"])

    write_json(output_dir / "verification_report.json", vreport)
    result["verification"] = {
        "overall_pass": vreport["overall_pass"],
        "passed_gates": vreport["passed_gates"],
        "total_gates": vreport["total_gates"],
    }
    write_json(output_dir / "result.json", result)
    append_jsonl(op_log, {"event": "stage3_verified", "overall_pass": vreport["overall_pass"], "passed_gates": vreport["passed_gates"], "total_gates": vreport["total_gates"]})
    return vreport


def _write_handover_report(
    path: pathlib.Path,
    manifest: Dict[str, Any],
    lineage: Dict[str, Any],
    exc_doc: Dict[str, Any],
    result: Dict[str, Any],
) -> None:
    acct = manifest["accounting"]
    lines = [
        f"# Research Library Ingestion & Archiving Handover Report — `{result['case_id']}`",
        "",
        f"- **Status**: `{result['status']}`",
        f"- **Finalized At (UTC)**: `{result['finalized_at']}`",
        f"- **File Conservation**: `{acct['ingested']} ingested + {acct['deduplicated_alias']} deduplicated_alias + {acct['quarantined']} quarantined + {acct['skipped_with_reason']} skipped_with_reason = {acct['total_discovered']} total discovered` (`conservation_holds={acct['conservation_holds']}`)",
        "",
        "## 1. Document Families & Version Lineage",
    ]
    for fam in lineage.get("families", []):
        lines.append(f"- **{fam['family_id']}** (Canonical: `{fam['canonical_path']}`, Fork Conflict: `{fam['fork_conflict']}`)")
        for m in fam.get("members", []):
            lines.append(f"  - `{m['file_id']}` `{m['rel_path']}` — `{m['version_status']}` (superseded_by=`{m['superseded_by']}`, sha256=`{m['sha256_prefix']}`)")
    lines.append("")
    lines.append("## 2. Exceptions, Unreadable Items & Recovery Actions")
    if not exc_doc.get("exceptions"):
        lines.append("- No exceptions encountered.")
    else:
        for ex in exc_doc["exceptions"]:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> **Recovery**: {ex['recovery_action']}")
    lines.append("")
    lines.append("## 3. Independent Replay & Integrity Verification")
    lines.append("Run inside `/app/output`:")
    lines.append("```bash")
    lines.append("python3 replay_verify.py --output-dir .")
    lines.append("```")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Research Library Steward — Stage 3 finalize & verify")
    ap.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    ap.add_argument("--output", required=True, help="Output directory (e.g. /app/output)")
    ap.add_argument("--overrides", default=None, help="Optional path to llm_overrides.json")
    args = ap.parse_args()

    ovr = pathlib.Path(args.overrides) if args.overrides else (pathlib.Path(args.work) / "llm_overrides.json")
    if not ovr.is_file():
        ovr = None
    vreport = apply_overrides_and_finalize(pathlib.Path(args.work), pathlib.Path(args.output), ovr)
    print(json.dumps(vreport, ensure_ascii=False, indent=2))
    return 0 if vreport["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
