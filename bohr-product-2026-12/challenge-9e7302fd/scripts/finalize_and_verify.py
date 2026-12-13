#!/usr/bin/env python3
"""Stage 3 Finalizer, Author-Ready Review Report Renderer, and 8-Gate Verifier
for methods-stats-auditor (challenge-9e7302fd)."""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from review_common import (
    FIVE_FACETS,
    SIX_DIMENSIONS,
    VALID_FINDING_TYPES,
    VALID_SEVERITIES,
    append_jsonl,
    extract_document,
    sha256_file,
    utc_now_iso,
    verify_quote_in_text,
    write_json,
)
from stat_math import evaluate_percentage_consistency, evaluate_statcheck


FACET_IDS = [f[0] for f in FIVE_FACETS]
FACET_ZH = dict(FIVE_FACETS)


def _merge_overrides(result: Dict[str, Any], ov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not ov:
        return result

    if isinstance(ov.get("facet_assessments"), list):
        by_f = {fa["facet"]: dict(fa) for fa in result.get("facet_assessments", [])}
        for u in ov["facet_assessments"]:
            if isinstance(u, dict) and u.get("facet"):
                fid = str(u["facet"])
                base = by_f.get(fid, {"facet": fid, "facet_zh": FACET_ZH.get(fid, fid), "status": "needs_human_verification", "summary": ""})
                base.update({k: v for k, v in u.items() if v is not None})
                base["facet_zh"] = FACET_ZH.get(fid, base.get("facet_zh", fid))
                by_f[fid] = base
        result["facet_assessments"] = [by_f[f] for f in FACET_IDS if f in by_f] + [v for k, v in by_f.items() if k not in FACET_IDS]

    if isinstance(ov.get("findings"), list):
        kept = list(result.get("findings", []))
        if ov.get("replace_signal_findings", True):
            kept = [f for f in kept if f.get("check_ref") != "signal_scan"]
        existing_ids = {f.get("finding_id") for f in kept}
        for nf in ov["findings"]:
            if not isinstance(nf, dict):
                continue
            fid = str(nf.get("finding_id") or f"M{len(kept)+1:03d}")
            nf_copy = dict(nf)
            nf_copy["finding_id"] = fid
            if fid in existing_ids:
                kept = [nf_copy if f.get("finding_id") == fid else f for f in kept]
            else:
                kept.append(nf_copy)
                existing_ids.add(fid)
        result["findings"] = kept

    if ov.get("executive_summary"):
        result["summary"]["executive_summary"] = ov["executive_summary"]
    if isinstance(ov.get("six_dimension_coverage"), dict):
        result["six_dimension_coverage"].update(ov["six_dimension_coverage"])
    if isinstance(ov.get("uncertainty"), list):
        kept_u = [u for u in result.get("uncertainty", []) if u.get("item") != "stage2_pending"]
        result["uncertainty"] = kept_u + ov["uncertainty"]
    else:
        result["uncertainty"] = [u for u in result.get("uncertainty", []) if u.get("item") != "stage2_pending"]
    if isinstance(ov.get("change_records"), list):
        result["change_records"].extend(ov["change_records"])
    if isinstance(ov.get("custom_output_contract_fields"), dict):
        for k, v in ov["custom_output_contract_fields"].items():
            result[k] = v

    # Refresh counts
    counts: Dict[str, int] = {}
    sev_counts: Dict[str, int] = {}
    for f in result["findings"]:
        ft = str(f.get("finding_type", "unknown"))
        sv = str(f.get("severity", "unknown"))
        counts[ft] = counts.get(ft, 0) + 1
        sev_counts[sv] = sev_counts.get(sv, 0) + 1
    result["summary"]["findings_count"] = len(result["findings"])
    result["summary"]["by_finding_type"] = counts
    result["summary"]["by_severity"] = sev_counts
    result["summary"]["stage"] = "stage3_finalized"

    has_unreadable = result["summary"].get("unreadable_or_corrupt_files", 0) > 0
    if ov.get("case_status_override") in ("completed", "partial", "blocked"):
        result["status"] = ov["case_status_override"]
    else:
        result["status"] = "partial" if has_unreadable else "completed"
    return result


def _write_checklist_csv(path: pathlib.Path, findings: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "finding_id", "facet", "finding_type", "severity", "title",
            "source_locators", "verbatim_quotes", "rationale", "revision_suggestion",
        ])
        for fd in findings:
            evs = fd.get("evidence") or []
            locs = "; ".join(f"{e.get('source_file', '')}@{e.get('locator', '')}({e.get('section', '')})" for e in evs if isinstance(e, dict))
            qs = " | ".join(str(e.get("verbatim_quote", ""))[:160] for e in evs if isinstance(e, dict))
            w.writerow([
                fd.get("finding_id", ""),
                fd.get("facet", ""),
                fd.get("finding_type", ""),
                fd.get("severity", ""),
                fd.get("title", ""),
                locs,
                qs,
                fd.get("rationale", ""),
                fd.get("revision_suggestion", ""),
            ])


def _render_report_md(result: Dict[str, Any]) -> str:
    lines: List[str] = [
        f"# Research Methods & Statistical Review Report — `{result['case_id']}`",
        "",
        f"- **Audit Status**: `{result['status']}`",
        f"- **Findings Count**: `{result['summary'].get('findings_count', 0)}` | **By Type**: `{result['summary'].get('by_finding_type', {})}` | **By Severity**: `{result['summary'].get('by_severity', {})}`",
        f"- **Scope & Boundary**: {result.get('scope_and_boundary_notice', '')}",
        "",
    ]
    if result.get("summary", {}).get("executive_summary"):
        lines.extend(["## Executive Summary", result["summary"]["executive_summary"], ""])

    lines.extend([
        "## 1. Five-Facet Assessment Overview",
        "",
        "| Facet | Status | Summary |",
        "|---|---|---|",
    ])
    for fa in result.get("facet_assessments", []):
        s = str(fa.get("summary", "")).replace("|", "\\|")
        lines.append(f"| `{fa['facet']}` ({fa.get('facet_zh', '')}) | `{fa.get('status', '')}` | {s} |")

    lines.extend([
        "",
        "## 2. Itemized Author-Ready Review Sheet",
        "",
        "| ID | Facet | Type | Severity | Location | Finding & Revision Guidance |",
        "|---|---|---|---|---|---|",
    ])
    for fd in result.get("findings", []):
        evs = fd.get("evidence") or []
        loc = "; ".join(f"`{e.get('source_file', '')}@{e.get('locator', '')}`" for e in evs if isinstance(e, dict)) or "*(absence / whole manuscript)*"
        title = str(fd.get("title", "")).replace("|", "\\|")
        rev = str(fd.get("revision_suggestion", "")).replace("|", "\\|")
        lines.append(
            f"| `{fd.get('finding_id')}` | `{fd.get('facet')}` | `{fd.get('finding_type')}` | `{fd.get('severity')}` | {loc} | **{title}** — {rev} |"
        )

    lines.extend(["", "## 3. Detailed Evidence & Verbatim Quotes"])
    for fd in result.get("findings", []):
        lines.append(f"\n### `{fd.get('finding_id')}` [{fd.get('finding_type')} / {fd.get('severity')}] {fd.get('title')}")
        lines.append(f"- **Facet**: `{fd.get('facet')}`")
        lines.append(f"- **Rationale**: {fd.get('rationale', '')}")
        lines.append(f"- **Revision Suggestion**: {fd.get('revision_suggestion', '')}")
        for e in (fd.get("evidence") or []):
            if isinstance(e, dict):
                lines.append(f"- **Evidence**: `{e.get('source_file')}@{e.get('locator')}` ({e.get('section', '')}) — `\"{e.get('verbatim_quote', '')}\"`")

    if result.get("uncertainty"):
        lines.append("\n## 4. Unresolved Uncertainty & Human-Verification Items")
        for u in result["uncertainty"]:
            lines.append(f"- **{u.get('item')}**: {u.get('reason')} *(Impact: {u.get('impact', 'n/a')})*")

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

    # G2: Five core facets & six-dimension coverage complete
    g2_issues: List[str] = []
    present_facets = {fa.get("facet") for fa in (result.get("facet_assessments") or [])}
    miss_facets = [f for f in FACET_IDS if f not in present_facets]
    if miss_facets:
        g2_issues.append(f"Missing mandatory core facets: {miss_facets}")
    six_cov = result.get("six_dimension_coverage") or {}
    miss_dims = [d[0] for d in SIX_DIMENSIONS if d[0] not in six_cov]
    if miss_dims:
        g2_issues.append(f"Missing six-dimension coverage entries: {miss_dims}")
    gates.append({"gate": "G2_five_facet_and_six_dim_coverage", "pass": not g2_issues, "issues": g2_issues})

    # G3: Evidence Anchor & Verbatim Back-Link Gate
    g3_issues: List[str] = []
    text_cache: Dict[str, Tuple[bool, str]] = {}

    def get_source_text(sf: str) -> Tuple[bool, str]:
        base = sf.split("#", 1)[0]
        if base in text_cache:
            return text_cache[base]
        tp = input_dir / base
        if not tp.is_file():
            text_cache[base] = (False, "")
            return False, ""
        doc = extract_document(tp, base)
        ok = doc["parse_status"] == "ok" and bool(doc["text"])
        text_cache[base] = (ok, doc["text"])
        return ok, doc["text"]

    for fd in (result.get("findings") or []):
        fid = fd.get("finding_id", "unknown")
        ft = fd.get("finding_type")
        evs = fd.get("evidence") or []
        if ft == "confirmed_numeric_or_method_error":
            if not any(isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote") for e in evs):
                g3_issues.append(f"UNGROUNDED_ERROR: Finding '{fid}' is confirmed_numeric_or_method_error without source_file + verbatim_quote.")
        for e in evs:
            if not isinstance(e, dict):
                continue
            sf = str(e.get("source_file") or "")
            q = str(e.get("verbatim_quote") or "")
            if not sf or not q:
                continue
            ok, stext = get_source_text(sf)
            if not ok:
                g3_issues.append(f"MISSING_SOURCE: Finding '{fid}' cites unreadable/missing '{sf}'.")
                continue
            m = verify_quote_in_text(q, stext)
            if not m["matched"]:
                g3_issues.append(f"QUOTE_NOT_FOUND: Finding '{fid}' quote not found in '{sf}': {q[:80]!r}")
    gates.append({"gate": "G3_verbatim_evidence_backlink", "pass": not g3_issues, "issues": g3_issues})

    # G4: Finding-Type & Severity Calibration Gate (no blurring missing vs error, no severity inflation)
    g4_issues: List[str] = []
    for fd in (result.get("findings") or []):
        fid = fd.get("finding_id", "unknown")
        ft = fd.get("finding_type")
        sv = fd.get("severity")
        if ft not in VALID_FINDING_TYPES:
            g4_issues.append(f"INVALID_FINDING_TYPE: '{fid}' has '{ft}'.")
        if sv not in VALID_SEVERITIES:
            g4_issues.append(f"INVALID_SEVERITY: '{fid}' has '{sv}'.")
        if ft in ("verified_consistent", "needs_human_verification") and sv != "none":
            g4_issues.append(f"SEVERITY_MISCALIBRATION: '{fid}' ({ft}) must have severity='none', got '{sv}'.")
        if ft == "advisory_suggestion" and sv in ("critical", "major"):
            g4_issues.append(f"SEVERITY_INFLATION: '{fid}' (advisory_suggestion) cannot have severity='{sv}'.")
        if ft == "unreported_or_missing_evidence" and sv == "critical":
            g4_issues.append(f"MISSING_INFLATED_TO_CRITICAL: '{fid}' (unreported_or_missing_evidence) should not be auto-labeled critical without confirmed error.")
        if ft in ("confirmed_numeric_or_method_error", "unreported_or_missing_evidence", "reporting_norm_gap"):
            if not str(fd.get("revision_suggestion") or "").strip():
                g4_issues.append(f"MISSING_REVISION_GUIDANCE: '{fid}' lacks actionable revision_suggestion.")
    gates.append({"gate": "G4_type_and_severity_calibration", "pass": not g4_issues, "issues": g4_issues})

    # G5: Deterministic Statistical Recomputation Reconciliation Gate
    g5_issues: List[str] = []
    sv_obj = result.get("statistical_verification") or {}
    for sc in (sv_obj.get("statcheck_checks") or []):
        try:
            re_ev = evaluate_statcheck(sc["test_type"], str(sc["stat_reported"]), sc["p_operator"], str(sc["p_reported"]), df1=sc.get("df1"), df2=sc.get("df2"))
            if abs(re_ev["p_recomputed_two_tailed"] - float(sc["p_recomputed_two_tailed"])) > 1e-4:
                g5_issues.append(f"STATCHECK_MATH_DRIFT: {sc.get('verbatim_quote')} reported {sc['p_recomputed_two_tailed']} vs {re_ev['p_recomputed_two_tailed']}")
        except Exception as exc:
            g5_issues.append(f"STATCHECK_REVERIFY_ERROR: {exc}")
    for pc in (sv_obj.get("percentage_checks") or []):
        re_pc = evaluate_percentage_consistency(int(pc["k"]), int(pc["n"]), str(pc["reported_pct"]))
        if re_pc["consistent"] != pc["consistent"]:
            g5_issues.append(f"PCT_MATH_DRIFT: {pc.get('verbatim_quote')}")
    gates.append({"gate": "G5_statistical_recomputation_integrity", "pass": not g5_issues, "issues": g5_issues})

    # G6: Honest Case Status vs Unreadable Inputs
    g6_issues: List[str] = []
    unreadable_cnt = result.get("summary", {}).get("unreadable_or_corrupt_files", 0)
    if unreadable_cnt > 0 and result.get("status") == "completed":
        g6_issues.append(f"DISHONEST_COMPLETED_STATUS: {unreadable_cnt} unreadable/corrupt input file(s) exist, yet status='completed'.")
    gates.append({"gate": "G6_honest_status_and_exceptions", "pass": not g6_issues, "issues": g6_issues})

    # G7: Scope & Boundary Honesty Gate
    g7_issues: List[str] = []
    if not str(result.get("scope_and_boundary_notice") or "").strip():
        g7_issues.append("Missing scope_and_boundary_notice.")
    gates.append({"gate": "G7_scope_and_boundary_honesty", "pass": not g7_issues, "issues": g7_issues})

    # G8: Output Contract Compliance Gate
    g8_issues: List[str] = []
    if not str(result.get("case_id") or "").strip():
        g8_issues.append("Missing case_id.")
    for core in ("status", "facet_assessments", "findings", "statistical_verification", "sources", "uncertainty", "change_records"):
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

    ov_path = work_dir / "review_overrides.json"
    ov = json.loads(ov_path.read_text(encoding="utf-8")) if ov_path.is_file() else None
    result = _merge_overrides(result, ov)

    write_json(output_dir / "review_checklist.json", {
        "case_id": result["case_id"],
        "facet_assessments": result["facet_assessments"],
        "six_dimension_coverage": result["six_dimension_coverage"],
        "findings": result["findings"],
    })
    _write_checklist_csv(output_dir / "review_checklist.csv", result["findings"])
    write_json(output_dir / "statistical_verification_ledger.json", result["statistical_verification"])
    (output_dir / "review_report.md").write_text(_render_report_md(result), encoding="utf-8")

    replay_src = SCRIPT_DIR / "replay_stats_audit.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_stats_audit.py")

    append_jsonl(output_dir / "audit_log.jsonl", {
        "ts": utc_now_iso(), "event": "stage3_finalize", "case_id": result["case_id"], "overrides_applied": bool(ov),
    })

    expected = [
        "review_checklist.json",
        "review_checklist.csv",
        "statistical_verification_ledger.json",
        "review_report.md",
        "audit_log.jsonl",
        "replay_stats_audit.py",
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
    lines = []
    for rel in sorted(expected + ["result.json", "verification_report.json"]):
        p = output_dir / rel
        if p.is_file():
            lines.append(f"{sha256_file(p)}  {rel}")
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ver


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 3 finalize review & run 8 verification gates.")
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    ver = finalize(pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps(ver, ensure_ascii=False, indent=2))
    return 0 if ver["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
