#!/usr/bin/env python3
"""Stage 3 Finalizer, Diagnostic Report Renderer, and 8-Gate Verifier
for challenge-8354c69a (experiment-anomaly-attributor)."""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import shutil
import sys
from typing import Any, Dict, List, Optional

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from signal_common import (
    SIX_ELEMENTS,
    VALID_EVIDENCE_STRENGTH,
    append_jsonl,
    modified_z,
    sha256_file,
    utc_now_iso,
    write_json,
)


REQUIRED_SIX_ELEMENTS = [e[0] for e in SIX_ELEMENTS]
VAGUE_ACTION_PHRASES = {"check data quality", "review data", "check again", "检查数据质量", "复查数据", "进一步确认"}


def _merge_overrides(result: Dict[str, Any], ov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not ov:
        return result

    if ov.get("executive_summary"):
        result["summary"]["executive_summary"] = ov["executive_summary"]
    if isinstance(ov.get("trends_override"), list):
        result["trends"] = ov["trends_override"]
    if isinstance(ov.get("extra_anomalies"), list):
        start = len(result.get("anomalies", []))
        for idx, ea in enumerate(ov["extra_anomalies"], start + 1):
            if isinstance(ea, dict):
                ea_copy = dict(ea)
                ea_copy.setdefault("anomaly_id", f"A{idx:03d}")
                result["anomalies"].append(ea_copy)
    if isinstance(ov.get("candidate_causes"), list) and ov["candidate_causes"]:
        result["candidate_causes"] = ov["candidate_causes"]
    if isinstance(ov.get("verification_steps"), list) and ov["verification_steps"]:
        result["verification_steps"] = ov["verification_steps"]
    if isinstance(ov.get("followup_experiments"), list) and ov["followup_experiments"]:
        result["followup_experiments"] = ov["followup_experiments"]
    if isinstance(ov.get("six_elements_crossref"), dict):
        result["six_elements_crossref"].update(ov["six_elements_crossref"])
    if isinstance(ov.get("extra_source_ambiguities"), list):
        result["source_ambiguities"].extend(ov["extra_source_ambiguities"])
    if isinstance(ov.get("uncertainty"), list):
        kept = [u for u in result.get("uncertainty", []) if u.get("item") != "stage2_pending"]
        result["uncertainty"] = kept + ov["uncertainty"]
    else:
        result["uncertainty"] = [u for u in result.get("uncertainty", []) if u.get("item") != "stage2_pending"]
    if isinstance(ov.get("change_records"), list):
        result["change_records"].extend(ov["change_records"])
    if isinstance(ov.get("custom_output_contract_fields"), dict):
        for k, v in ov["custom_output_contract_fields"].items():
            result[k] = v

    result["summary"]["trends_count"] = len(result.get("trends", []))
    result["summary"]["anomalies_count"] = len(result.get("anomalies", []))
    result["summary"]["causes_count"] = len(result.get("candidate_causes", []))
    result["summary"]["stage"] = "stage3_finalized"

    has_unreadable = result["summary"].get("unreadable_or_corrupt_files", 0) > 0
    if ov.get("case_status_override") in ("completed", "partial", "blocked"):
        result["status"] = ov["case_status_override"]
    else:
        result["status"] = "partial" if has_unreadable else "completed"
    return result


def _write_anomaly_csv(path: pathlib.Path, anomalies: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "anomaly_id", "source_file", "sheet", "locator", "sample_id", "column",
            "anomaly_type", "severity", "observed_value", "baseline_median", "modified_z",
            "threshold_used", "detail",
        ])
        for a in anomalies:
            w.writerow([
                a.get("anomaly_id", ""),
                a.get("source_file", ""),
                a.get("sheet", ""),
                a.get("locator", ""),
                a.get("sample_id", ""),
                a.get("column", ""),
                a.get("anomaly_type", ""),
                a.get("severity", ""),
                a.get("observed_value", ""),
                a.get("baseline_median", ""),
                a.get("modified_z", ""),
                a.get("threshold_used", ""),
                a.get("detail", ""),
            ])


def _render_report_md(result: Dict[str, Any]) -> str:
    s = result.get("summary", {})
    lines: List[str] = [
        f"# Experimental Result Interpretation & Anomaly Attribution Report — `{result['case_id']}`",
        "",
        f"- **Status**: `{result['status']}`",
        f"- **Scope**: `{s.get('files_inventoried', 0)}` files | `{s.get('tables_or_sheets_analyzed', 0)}` tables/sheets | `{s.get('raw_traces_analyzed', 0)}` raw traces | `{s.get('anomalies_count', 0)}` anomalies | `{s.get('batch_shifts_count', 0)}` group/batch shifts",
        f"- **Grounding Boundary**: {result.get('grounding_and_ambiguity_notice', '')}",
        "",
    ]
    if s.get("executive_summary"):
        lines.extend(["## Executive Summary", s["executive_summary"], ""])

    lines.extend(["## 1. Result Trends & Baselines", ""])
    if result.get("trends"):
        lines.append("| Source / Sheet | Metric | Direction | n | Baseline Median (IQR) | Slope / R² / Spearman ρ | Peak |")
        lines.append("|---|---|---|---:|---|---|---|")
        for t in result["trends"][:25]:
            lines.append(
                f"| `{t.get('source_file')}@{t.get('sheet')}` | `{t.get('y_variable')}` | `{t.get('direction')}` | {t.get('n', '')} | {t.get('baseline_median')} ({t.get('baseline_iqr')}) | {t.get('slope')} / {t.get('r2')} / {t.get('spearman_rho')} | ({t.get('peak_x')}, {t.get('peak_y')}) |"
            )
    else:
        lines.append("*(No multi-point numeric trends detected.)*")

    lines.extend(["", "## 2. Localized Anomalies (Exact Row / Trace Coordinates)", ""])
    if result.get("anomalies"):
        lines.append("| ID | Locator | Column | Type / Severity | Observed vs Baseline | Mod Z | Threshold |")
        lines.append("|---|---|---|---|---|---:|---|")
        for a in result["anomalies"][:40]:
            lines.append(
                f"| `{a.get('anomaly_id')}` | `{a.get('locator')}` | `{a.get('column')}` | `{a.get('anomaly_type')}` / `{a.get('severity')}` | {a.get('observed_value')} vs {a.get('baseline_median')} | {a.get('modified_z', '')} | `{a.get('threshold_used')}` |"
            )
    else:
        lines.append("*(No observations exceeded configured deterministic anomaly thresholds.)*")

    lines.extend(["", "## 3. Ranked Candidate Causes (Support vs Exclusion Matrix)", ""])
    for c in result.get("candidate_causes", []):
        lines.extend([
            f"### `{c.get('cause_id')}` (Rank {c.get('rank')}, `{c.get('evidence_strength')}`): {c.get('hypothesis')}",
            f"- **Supporting Evidence**: {'; '.join(str(x) for x in (c.get('supporting_evidence') or []))}",
            f"- **Excluding / Counter-Evidence**: {'; '.join(str(x) for x in (c.get('excluding_or_counter_evidence') or []))}",
            f"- **Correlation vs Causation Risk**: {c.get('correlation_vs_causation_risk', '')}",
            f"- **Discriminating Test**: {c.get('discriminating_test', '')}",
            "",
        ])

    lines.extend(["## 4. Executable Verification Steps (Second-Person Checklist)", ""])
    for v in result.get("verification_steps", []):
        lines.append(f"- **`{v.get('step_id')}`** (linked `{v.get('linked_cause_id')}`): {v.get('action')} -> *Expected*: {v.get('expected_outcome')}")

    lines.extend(["", "## 5. Follow-Up Experiment Proposals", ""])
    for e in result.get("followup_experiments", []):
        lines.append(f"- **`{e.get('exp_id')}`** (linked `{e.get('linked_cause_id')}`): {e.get('proposal')} *(Confirm before run: {e.get('confirmation_required')})*")

    lines.extend(["", "## 6. Six-Element Cross-Reference & Source Ambiguities", ""])
    for k, v in (result.get("six_elements_crossref") or {}).items():
        lines.append(f"- **`{k}`**: {v}")
    if result.get("source_ambiguities"):
        lines.append("\n### Preserved Source Unit / Method / Threshold Ambiguities")
        for amb in result["source_ambiguities"][:15]:
            lines.append(f"- `{amb.get('source_file', '')}@{amb.get('sheet', '')}` (`{amb.get('column', '')}`): {amb.get('note', '')}")

    return "\n".join(lines) + "\n"


def run_eight_gates(
    result: Dict[str, Any],
    input_dir: pathlib.Path,
    output_dir: pathlib.Path,
    contract_fields: List[str],
    expected_artifacts: List[str],
) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []

    # G1: Artifacts complete
    g1_issues = [f"Missing or empty artifact: {rel}" for rel in expected_artifacts if not (output_dir / rel).is_file() or (output_dir / rel).stat().st_size == 0]
    gates.append({"gate": "G1_artifacts_complete", "pass": not g1_issues, "issues": g1_issues})

    # G2: Five interpretation segments + six elements crossref complete
    g2_issues: List[str] = []
    for seg in ("trends", "anomalies", "candidate_causes", "verification_steps", "followup_experiments"):
        if seg not in result or not isinstance(result[seg], list):
            g2_issues.append(f"Missing or invalid segment '{seg}'.")
    if not result.get("candidate_causes"):
        g2_issues.append("candidate_causes must contain at least 1 ranked hypothesis.")
    if not result.get("verification_steps"):
        g2_issues.append("verification_steps must contain at least 1 concrete check.")
    if not result.get("followup_experiments"):
        g2_issues.append("followup_experiments must contain at least 1 follow-up recommendation.")
    six_cr = result.get("six_elements_crossref") or {}
    miss_six = [k for k in REQUIRED_SIX_ELEMENTS if not str(six_cr.get(k) or "").strip()]
    if miss_six:
        g2_issues.append(f"Missing six_elements_crossref entries: {miss_six}")
    gates.append({"gate": "G2_five_segments_and_six_elements", "pass": not g2_issues, "issues": g2_issues})

    # G3: Exact Data-Row / File Provenance Gate for all anomalies
    g3_issues: List[str] = []
    for a in (result.get("anomalies") or []):
        aid = a.get("anomaly_id", "unknown")
        sf = str(a.get("source_file") or "")
        loc = str(a.get("locator") or "")
        thr = str(a.get("threshold_used") or "")
        if not sf or not loc or not thr:
            g3_issues.append(f"ANOMALY_MISSING_PROVENANCE: '{aid}' lacks source_file, locator, or threshold_used.")
            continue
        if sf != "raw_trace_cohort" and not (input_dir / sf).is_file():
            g3_issues.append(f"ANOMALY_SOURCE_NOT_FOUND: '{aid}' cites missing input file '{sf}'.")
    gates.append({"gate": "G3_anomaly_row_file_provenance", "pass": not g3_issues, "issues": g3_issues})

    # G4: Reproducible Statistical Recomputation Integrity Gate
    g4_issues: List[str] = []
    for a in (result.get("anomalies") or []):
        if a.get("modified_z") is not None and a.get("observed_value") is not None and a.get("baseline_median") is not None and a.get("baseline_mad"):
            re_z = modified_z(float(a["observed_value"]), float(a["baseline_median"]), float(a["baseline_mad"]))
            if re_z is not None and abs(re_z - float(a["modified_z"])) > 0.05:
                g4_issues.append(f"MOD_Z_DRIFT: {a.get('anomaly_id')} reported {a['modified_z']} vs recomputed {round(re_z, 4)}")
    gates.append({"gate": "G4_statistical_recomputation_integrity", "pass": not g4_issues, "issues": g4_issues})

    # G5: Hypothesis Discipline & Executable Verification Step Gate
    g5_issues: List[str] = []
    cause_ids = set()
    for c in (result.get("candidate_causes") or []):
        cid = str(c.get("cause_id") or "")
        cause_ids.add(cid)
        if c.get("evidence_strength") not in VALID_EVIDENCE_STRENGTH:
            g5_issues.append(f"INVALID_EVIDENCE_STRENGTH: '{cid}' has '{c.get('evidence_strength')}'.")
        if not (c.get("supporting_evidence") or []):
            g5_issues.append(f"CAUSE_MISSING_SUPPORT: '{cid}' lacks supporting_evidence.")
        if not (c.get("excluding_or_counter_evidence") or []):
            g5_issues.append(f"CAUSE_MISSING_EXCLUSION: '{cid}' lacks excluding_or_counter_evidence (no elimination analysis).")
        if not str(c.get("correlation_vs_causation_risk") or "").strip():
            g5_issues.append(f"CAUSE_MISSING_CAUSATION_GUARD: '{cid}' lacks correlation_vs_causation_risk.")
    for v in (result.get("verification_steps") or []):
        act = str(v.get("action") or "").strip()
        if len(act) < 15 or act.lower() in VAGUE_ACTION_PHRASES:
            g5_issues.append(f"VAGUE_VERIFICATION_STEP: '{v.get('step_id')}' action is too vague: {act!r}")
    gates.append({"gate": "G5_hypothesis_and_actionability_discipline", "pass": not g5_issues, "issues": g5_issues})

    # G6: Honest Ambiguity & Unreadable-Input Status Gate
    g6_issues: List[str] = []
    if not str(result.get("grounding_and_ambiguity_notice") or "").strip():
        g6_issues.append("Missing grounding_and_ambiguity_notice.")
    unreadable_cnt = result.get("summary", {}).get("unreadable_or_corrupt_files", 0)
    if unreadable_cnt > 0 and result.get("status") == "completed":
        g6_issues.append(f"DISHONEST_COMPLETED_STATUS: {unreadable_cnt} unreadable/corrupt file(s) exist, yet status='completed'.")
    gates.append({"gate": "G6_ambiguity_and_status_honesty", "pass": not g6_issues, "issues": g6_issues})

    # G7: Verification & Follow-up Linkage Traceability Gate
    g7_issues: List[str] = []
    for v in (result.get("verification_steps") or []):
        lc = str(v.get("linked_cause_id") or "")
        if lc and cause_ids and lc not in cause_ids:
            g7_issues.append(f"ORPHAN_VERIFICATION_LINK: '{v.get('step_id')}' references unknown cause '{lc}'.")
    for e in (result.get("followup_experiments") or []):
        lc = str(e.get("linked_cause_id") or "")
        if lc and cause_ids and lc not in cause_ids:
            g7_issues.append(f"ORPHAN_FOLLOWUP_LINK: '{e.get('exp_id')}' references unknown cause '{lc}'.")
    gates.append({"gate": "G7_verification_and_followup_linkage", "pass": not g7_issues, "issues": g7_issues})

    # G8: Output Contract Compliance Gate
    g8_issues: List[str] = []
    if not str(result.get("case_id") or "").strip():
        g8_issues.append("Missing case_id.")
    for core in ("status", "trends", "anomalies", "candidate_causes", "verification_steps", "followup_experiments", "sources", "uncertainty", "change_records"):
        if core not in result:
            g8_issues.append(f"Missing core field '{core}'.")
    for cf in contract_fields:
        if cf not in result or result[cf] is None:
            g8_issues.append(f"Missing or null output_contract field '{cf}'.")
    gates.append({"gate": "G8_output_contract_compliance", "pass": not g8_issues, "issues": g8_issues})

    return {
        "verified_at": utc_now_iso(),
        "overall_pass": all(g["pass"] for g in gates),
        "passed_count": sum(1 for g in gates if g["pass"]),
        "total_gates": len(gates),
        "gates": gates,
    }


def finalize(work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    state = json.loads((work_dir / "engine_state.json").read_text(encoding="utf-8"))
    input_dir = pathlib.Path(state["input_dir"])
    result = state["early_result"]

    ov_path = work_dir / "attribution_overrides.json"
    ov = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else None
    result = _merge_overrides(result, ov)

    write_json(output_dir / "trend_summary.json", {"case_id": result["case_id"], "trends": result["trends"], "trace_cohort_summary": result.get("trace_cohort_summary", {})})
    write_json(output_dir / "anomaly_table.json", {"case_id": result["case_id"], "anomalies": result["anomalies"], "batch_and_group_shifts": result.get("batch_and_group_shifts", [])})
    _write_anomaly_csv(output_dir / "anomaly_table.csv", result["anomalies"])
    write_json(output_dir / "cause_matrix.json", {"case_id": result["case_id"], "candidate_causes": result["candidate_causes"]})
    write_json(output_dir / "verification_checklist.json", {
        "case_id": result["case_id"],
        "verification_steps": result["verification_steps"],
        "followup_experiments": result["followup_experiments"],
    })
    (output_dir / "diagnostic_report.md").write_text(_render_report_md(result), encoding="utf-8")

    replay_src = SCRIPT_DIR / "replay_anomaly_audit.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_anomaly_audit.py")

    append_jsonl(output_dir / "audit_log.jsonl", {
        "ts": utc_now_iso(), "event": "stage3_finalize", "case_id": result["case_id"], "overrides_applied": bool(ov),
    })

    expected = [
        "trend_summary.json",
        "anomaly_table.json",
        "anomaly_table.csv",
        "cause_matrix.json",
        "verification_checklist.json",
        "diagnostic_report.md",
        "audit_log.jsonl",
        "replay_anomaly_audit.py",
    ]
    cfields = state.get("contract", {}).get("output_contract_fields") or []
    ver = run_eight_gates(result, input_dir, output_dir, cfields, expected)
    result["verification"] = {
        "overall_pass": ver["overall_pass"],
        "passed_count": ver["passed_count"],
        "total_gates": ver["total_gates"],
        "verified_at": ver["verified_at"],
    }
    write_json(output_dir / "result.json", result)
    write_json(output_dir / "verification_report.json", ver)

    # SHA256SUMS.txt
    hashed_list = list(expected) + ["result.json", "verification_report.json"]
    for fig in (result.get("summary", {}).get("rendered_figures") or []):
        if (output_dir / fig).is_file():
            hashed_list.append(fig)
    lines = [f"{sha256_file(output_dir / rel)}  {rel}" for rel in sorted(hashed_list) if (output_dir / rel).is_file()]
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ver


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 3 finalize anomaly attribution & run 8 gates.")
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    ver = finalize(pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps(ver, ensure_ascii=False, indent=2))
    return 0 if ver["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
