#!/usr/bin/env python3
"""Stage 3 Merger, Report Renderer, Checksum Generator, and 8-Gate Verifier.

Merges Stage 1 deterministic computations (/app/work/engine_state.json) with optional
Stage 2 grounded semantic findings (/app/work/audit_findings.json), writes all structured
deliverables and feasibility_report.md under /app/output/, copies standalone replay_audit.py,
and enforces 8 mandatory deterministic verification gates (G1-G8).
"""

from __future__ import annotations

import argparse
import csv
from decimal import Decimal
import json
import pathlib
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_common import (
    SEVEN_DOMAINS,
    VALID_CHECK_STATUSES,
    VALID_PROVENANCE_TYPES,
    VALID_VERDICTS,
    append_jsonl,
    extract_document,
    fmt_decimal,
    sha256_file,
    to_decimal,
    utc_now_iso,
    verify_quote_in_text,
    write_json,
)


REQUIRED_DOMAIN_IDS = [d[0] for d in SEVEN_DOMAINS]
DOMAIN_ZH_MAP = dict(SEVEN_DOMAINS)


def _merge_stage2_findings(
    result: Dict[str, Any],
    findings: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if not findings:
        return result

    plan_by_id = {p["plan_id"]: p for p in result.get("plan_audits", [])}
    plan_updates = findings.get("plan_updates") or {}

    for pid, upd in plan_updates.items():
        if pid not in plan_by_id or not isinstance(upd, dict):
            continue
        pa = plan_by_id[pid]

        # Merge domain_checks by domain id
        existing_dc = {dc["domain"]: dc for dc in pa.get("domain_checks", [])}
        for udc in (upd.get("domain_checks") or []):
            if not isinstance(udc, dict) or not udc.get("domain"):
                continue
            dom = str(udc["domain"])
            base = existing_dc.get(dom, {
                "domain": dom,
                "domain_zh": DOMAIN_ZH_MAP.get(dom, dom),
                "status": "missing_prerequisite",
                "summary": "",
                "provenance_type": "plan_document",
                "evidence": [],
                "missing_items": [],
                "recommended_action": "",
            })
            merged = dict(base)
            for k in ("status", "summary", "provenance_type", "evidence", "missing_items", "recommended_action"):
                if k in udc and udc[k] is not None:
                    merged[k] = udc[k]
            merged["domain_zh"] = DOMAIN_ZH_MAP.get(dom, merged.get("domain_zh", dom))
            existing_dc[dom] = merged
        pa["domain_checks"] = [existing_dc[d] for d in REQUIRED_DOMAIN_IDS if d in existing_dc] + [
            v for k, v in existing_dc.items() if k not in REQUIRED_DOMAIN_IDS
        ]

        if upd.get("replace_blockers"):
            pa["blockers"] = []
        if isinstance(upd.get("extra_blockers"), list):
            for eb in upd["extra_blockers"]:
                if isinstance(eb, dict):
                    eb.setdefault("severity", "blocker")
                    pa["blockers"].append(eb)
        if isinstance(upd.get("conditions_for_proceeding"), list):
            if upd.get("replace_conditions"):
                pa["conditions_for_proceeding"] = list(upd["conditions_for_proceeding"])
            else:
                pa["conditions_for_proceeding"].extend(upd["conditions_for_proceeding"])

        # Recompute missing_information cleanly from merged domain_checks + extra_missing_information
        rebuilt_missing: List[str] = []
        for dc in pa.get("domain_checks", []):
            for mi in (dc.get("missing_items") or []):
                if mi not in rebuilt_missing:
                    rebuilt_missing.append(mi)
        if isinstance(upd.get("extra_missing_information"), list):
            for mi in upd["extra_missing_information"]:
                if mi not in rebuilt_missing:
                    rebuilt_missing.append(mi)
        pa["missing_information"] = rebuilt_missing

        # Allow verdict/action_bucket updates (Gate G6 will independently verify honesty!)
        if upd.get("verdict") in VALID_VERDICTS:
            pa["verdict"] = upd["verdict"]
        if upd.get("action_bucket"):
            pa["action_bucket"] = upd["action_bucket"]

    if findings.get("executive_summary"):
        result["summary"]["executive_summary"] = findings["executive_summary"]
    if findings.get("overall_verdict_override") in VALID_VERDICTS:
        result["overall_verdict"] = findings["overall_verdict_override"]
    if findings.get("recommended_plan_id_override"):
        result["recommended_plan_id"] = findings["recommended_plan_id_override"]
        result["version_comparison"]["recommended_plan_id"] = findings["recommended_plan_id_override"]
    if isinstance(findings.get("confirmation_items"), list):
        result["confirmation_and_escalation"].setdefault("stage2_confirmation_items", []).extend(
            findings["confirmation_items"]
        )
    if isinstance(findings.get("uncertainty"), list):
        # Replace stage2_pending placeholder while keeping real input exceptions
        kept = [u for u in result.get("uncertainty", []) if u.get("item") != "stage2_pending"]
        result["uncertainty"] = kept + findings["uncertainty"]
    if isinstance(findings.get("change_records"), list):
        result["change_records"].extend(findings["change_records"])
    if isinstance(findings.get("custom_output_contract_fields"), dict):
        for k, v in findings["custom_output_contract_fields"].items():
            result[k] = v

    # Refresh status honestly
    has_unreadable = result["summary"].get("unreadable_or_corrupt_files", 0) > 0
    if findings.get("case_status_override") in ("completed", "partial", "blocked"):
        result["status"] = findings["case_status_override"]
    else:
        result["status"] = "partial" if has_unreadable else "completed"

    result["summary"]["stage"] = "stage3_finalized"
    result["summary"]["note"] = "Merged Stage 1 deterministic arithmetic with Stage 2 grounded semantic audit."
    return result


def _write_checklist_csv(path: pathlib.Path, plan_audits: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "plan_id", "plan_version", "plan_verdict", "domain", "domain_zh",
            "status", "provenance_type", "evidence_sources", "missing_items", "summary", "recommended_action",
        ])
        for pa in plan_audits:
            for dc in pa.get("domain_checks", []):
                ev_srcs = "; ".join(
                    f"{e.get('source_file', '')}@{e.get('locator', '')}"
                    for e in (dc.get("evidence") or [])
                )
                w.writerow([
                    pa["plan_id"],
                    pa.get("plan_version", ""),
                    pa.get("verdict", ""),
                    dc.get("domain", ""),
                    dc.get("domain_zh", ""),
                    dc.get("status", ""),
                    dc.get("provenance_type", ""),
                    ev_srcs,
                    " | ".join(dc.get("missing_items") or []),
                    dc.get("summary", ""),
                    dc.get("recommended_action", ""),
                ])


def _render_feasibility_report_md(result: Dict[str, Any]) -> str:
    lines: List[str] = [
        f"# Experimental Plan Feasibility Audit Report — `{result['case_id']}`",
        "",
        f"- **Audit Status**: `{result['status']}`",
        f"- **Overall Verdict**: `{result['overall_verdict']}`",
        f"- **Recommended Plan**: `{result.get('recommended_plan_id')}`",
        f"- **Prospective Boundary**: {result.get('prospective_boundary_notice', '')}",
        "",
    ]
    if result.get("summary", {}).get("executive_summary"):
        lines.extend(["## Executive Summary", result["summary"]["executive_summary"], ""])

    lines.extend([
        "## 1. Version Comparison & Actionable Decision Matrix",
        "",
        "| Rank | Plan ID | Version | Verdict | Action Bucket | Hard Blockers | Conditions | Missing Info |",
        "|---:|---|---|---|---|---:|---:|---:|",
    ])
    for r in result.get("version_comparison", {}).get("ranking", []):
        lines.append(
            f"| {r['rank']} | `{r['plan_id']}` | `{r['plan_version']}` | `{r['verdict']}` | `{r['action_bucket']}` | {r['blocker_count']} | {r['condition_count']} | {r['missing_count']} |"
        )

    transitions = result.get("version_comparison", {}).get("transitions", [])
    if transitions:
        lines.append("\n### Cross-Version Evolution")
        for tr in transitions:
            lines.append(
                f"- **`{tr['from_plan_id']}` -> `{tr['to_plan_id']}`**: `{tr['verdict_change']}` | resolved: `{tr['resolved_blockers']}` | introduced: `{tr['introduced_blockers']}` | cost: `{tr['cost_old']} -> {tr['cost_new']}` | critical_path_days: `{tr['critical_path_days_old']} -> {tr['critical_path_days_new']}`"
            )

    lines.append("\n## 2. Detailed Per-Plan Seven-Domain Audits")
    for pa in result.get("plan_audits", []):
        lines.extend([
            f"\n### Plan `{pa['plan_id']}` ({pa.get('plan_version', '')}) — `{pa['verdict']}` (`{pa.get('action_bucket', '')}`)",
            "",
            "| Domain | Status | Provenance | Summary | Missing Items |",
            "|---|---|---|---|---|",
        ])
        for dc in pa.get("domain_checks", []):
            miss = "; ".join(dc.get("missing_items") or []) or "—"
            summ = str(dc.get("summary", "")).replace("|", "\\|")
            lines.append(
                f"| `{dc['domain']}` ({dc.get('domain_zh', '')}) | `{dc['status']}` | `{dc.get('provenance_type', '')}` | {summ} | {miss.replace('|', '/')} |"
            )

        if pa.get("blockers"):
            lines.append("\n**Hard Blockers (Must Redesign / Resolve Before Execution):**")
            for b in pa["blockers"]:
                lines.append(f"- `[{b.get('code', 'BLOCKER')}]` {b.get('detail', '')}")

        if pa.get("conditions_for_proceeding"):
            lines.append("\n**Conditions Required Before Proceeding (`有条件可行` 门禁清单):**")
            for c in pa["conditions_for_proceeding"]:
                lines.append(
                    f"- {c.get('condition', '')} *(Owner: {c.get('owner', 'TBD')}; Verification: {c.get('verification_method', 'TBD')})*"
                )

    lines.append("\n## 3. Sources & Uncertainty / Exceptions")
    for s in result.get("sources", []):
        lines.append(
            f"- `{s['source_file']}` (`{s['provenance_type']}`, parse=`{s['parse_status']}`, sha256=`{(s.get('sha256') or '')[:12]}`)"
        )
    if result.get("uncertainty"):
        lines.append("\n### Uncertainty & Unresolved Gaps")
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
    """Execute 8 deterministic verification gates (G1-G8)."""
    gates: List[Dict[str, Any]] = []

    # G1: Required artifacts present and non-empty
    g1_issues: List[str] = []
    for rel in expected_artifacts:
        p = output_dir / rel
        if not p.is_file() or p.stat().st_size == 0:
            g1_issues.append(f"Missing or empty artifact: {rel}")
    gates.append({"gate": "G1_artifacts_complete", "pass": not g1_issues, "issues": g1_issues})

    # G2: 100% 7-domain checklist coverage across every candidate plan
    g2_issues: List[str] = []
    plan_audits = result.get("plan_audits") or []
    if not plan_audits:
        g2_issues.append("No candidate plans audited in plan_audits.")
    for pa in plan_audits:
        pid = pa.get("plan_id", "unknown")
        present = {dc.get("domain") for dc in (pa.get("domain_checks") or [])}
        missing_doms = [d for d in REQUIRED_DOMAIN_IDS if d not in present]
        if missing_doms:
            g2_issues.append(f"Plan '{pid}' missing mandatory domains: {missing_doms}")
        for dc in (pa.get("domain_checks") or []):
            if dc.get("status") not in VALID_CHECK_STATUSES:
                g2_issues.append(f"Plan '{pid}' domain '{dc.get('domain')}' has invalid status '{dc.get('status')}'")
    gates.append({"gate": "G2_seven_domain_coverage", "pass": not g2_issues, "issues": g2_issues})

    # G3: Anti-Assumption Gate ("Absent != Satisfied")
    g3_issues: List[str] = []
    for pa in plan_audits:
        pid = pa.get("plan_id", "unknown")
        for dc in (pa.get("domain_checks") or []):
            if dc.get("status") == "pass":
                ev = dc.get("evidence") or []
                has_grounded_ev = any(
                    isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote")
                    for e in ev
                )
                if not has_grounded_ev:
                    g3_issues.append(
                        f"ABSENT_TREATED_AS_SATISFIED: Plan '{pid}' domain '{dc.get('domain')}' marked 'pass' without grounded source_file + verbatim_quote."
                    )
                if dc.get("missing_items"):
                    g3_issues.append(
                        f"CONTRADICTORY_PASS: Plan '{pid}' domain '{dc.get('domain')}' marked 'pass' while missing_items is non-empty."
                    )
    gates.append({"gate": "G3_anti_assumption_absent_ne_satisfied", "pass": not g3_issues, "issues": g3_issues})

    # G4: Programmatic Verbatim Evidence Back-Link Gate
    g4_issues: List[str] = []
    text_cache: Dict[str, Tuple[bool, str]] = {}

    def load_source_text(src_ref: str) -> Tuple[bool, str]:
        base_rel = src_ref.split("#", 1)[0]
        if base_rel in text_cache:
            return text_cache[base_rel]
        target = input_dir / base_rel
        if not target.is_file():
            text_cache[base_rel] = (False, "")
            return False, ""
        doc = extract_document(target, base_rel)
        ok = doc["parse_status"] == "ok" and bool(doc["text"])
        text_cache[base_rel] = (ok, doc["text"])
        return ok, doc["text"]

    for pa in plan_audits:
        pid = pa.get("plan_id", "unknown")
        for dc in (pa.get("domain_checks") or []):
            for ev in (dc.get("evidence") or []):
                if not isinstance(ev, dict):
                    continue
                sf = str(ev.get("source_file") or "")
                q = str(ev.get("verbatim_quote") or "")
                if not sf or not q:
                    continue
                ok, stext = load_source_text(sf)
                if not ok:
                    g4_issues.append(f"SOURCE_UNREADABLE_OR_MISSING: Plan '{pid}' domain '{dc.get('domain')}' cites missing/unreadable '{sf}'.")
                    continue
                m = verify_quote_in_text(q, stext)
                if not m["matched"]:
                    g4_issues.append(f"QUOTE_NOT_FOUND: Plan '{pid}' domain '{dc.get('domain')}' quote not found in '{sf}': {q[:80]!r}")
    gates.append({"gate": "G4_verbatim_evidence_backlink", "pass": not g4_issues, "issues": g4_issues})

    # G5: Deterministic Arithmetic Reconciliation Gate (Decimal re-verification)
    g5_issues: List[str] = []
    for pa in plan_audits:
        pid = pa.get("plan_id", "unknown")
        arith = pa.get("arithmetic") or {}
        bud = arith.get("budget") or {}
        if bud.get("line_items"):
            re_sum = Decimal("0")
            for row in bud["line_items"]:
                qty = to_decimal(row.get("quantity"))
                up = to_decimal(row.get("unit_price"))
                sub = to_decimal(row.get("subtotal"))
                if qty is not None and up is not None and sub is not None:
                    if qty * up != sub:
                        g5_issues.append(
                            f"ARITHMETIC_LINE_DRIFT: Plan '{pid}' item '{row.get('name')}' {qty}*{up} != {sub}"
                        )
                if sub is not None:
                    re_sum += sub
            oh = to_decimal(bud.get("overhead_amount")) or Decimal("0")
            re_sum += oh
            rep_total = to_decimal(bud.get("recomputed_total"))
            if rep_total is not None and rep_total != re_sum:
                g5_issues.append(
                    f"ARITHMETIC_TOTAL_DRIFT: Plan '{pid}' reported recomputed_total {rep_total} != verified sum {re_sum}"
                )
            cap = to_decimal(bud.get("budget_cap"))
            surplus = to_decimal(bud.get("surplus_or_deficit"))
            if cap is not None and rep_total is not None and surplus is not None:
                if (cap - rep_total) != surplus:
                    g5_issues.append(
                        f"ARITHMETIC_SURPLUS_DRIFT: Plan '{pid}' cap-total {cap - rep_total} != reported {surplus}"
                    )
    gates.append({"gate": "G5_decimal_arithmetic_reconciliation", "pass": not g5_issues, "issues": g5_issues})

    # G6: Actionable Verdict & Blocker/Condition Consistency Gate
    g6_issues: List[str] = []
    for pa in plan_audits:
        pid = pa.get("plan_id", "unknown")
        verdict = pa.get("verdict")
        blockers = pa.get("blockers") or []
        conditions = pa.get("conditions_for_proceeding") or []
        has_fail_domain = any(dc.get("status") in ("fail", "conflict") for dc in (pa.get("domain_checks") or []))
        if verdict not in VALID_VERDICTS:
            g6_issues.append(f"Plan '{pid}' invalid verdict '{verdict}'")
        if verdict == "feasible" and (blockers or has_fail_domain or pa.get("missing_information")):
            g6_issues.append(
                f"DISHONEST_FEASIBLE_VERDICT: Plan '{pid}' marked 'feasible' despite {len(blockers)} blocker(s), fail_domain={has_fail_domain}, or missing_info."
            )
        if verdict == "conditionally_feasible" and (blockers or has_fail_domain):
            g6_issues.append(
                f"HARD_BLOCKER_MASKED_AS_CONDITIONAL: Plan '{pid}' has hard blockers/failed domains yet verdict is 'conditionally_feasible' instead of 'infeasible'."
            )
        if verdict == "conditionally_feasible" and not conditions and not pa.get("missing_information"):
            g6_issues.append(
                f"UNACTIONABLE_CONDITIONAL: Plan '{pid}' marked 'conditionally_feasible' with empty conditions_for_proceeding and empty missing_information."
            )
    unreadable_cnt = result.get("summary", {}).get("unreadable_or_corrupt_files", 0)
    if unreadable_cnt > 0 and result.get("status") == "completed":
        g6_issues.append(
            f"DISHONEST_COMPLETED_STATUS: {unreadable_cnt} unreadable/corrupt input file(s) exist, yet result.status is 'completed' instead of 'partial'/'blocked'."
        )
    gates.append({"gate": "G6_verdict_and_honesty_consistency", "pass": not g6_issues, "issues": g6_issues})

    # G7: Prospective Boundary & Provenance Discipline Gate
    g7_issues: List[str] = []
    if not str(result.get("prospective_boundary_notice") or "").strip():
        g7_issues.append("Missing prospective_boundary_notice distinguishing planning contracts from real lab/vendor approvals.")
    for pa in plan_audits:
        for dc in (pa.get("domain_checks") or []):
            pt = dc.get("provenance_type")
            if pt and pt not in VALID_PROVENANCE_TYPES:
                g7_issues.append(f"Plan '{pa.get('plan_id')}' domain '{dc.get('domain')}' invalid provenance_type '{pt}'.")
    gates.append({"gate": "G7_prospective_boundary_and_provenance", "pass": not g7_issues, "issues": g7_issues})

    # G8: Output Contract Compliance Gate
    g8_issues: List[str] = []
    if not str(result.get("case_id") or "").strip():
        g8_issues.append("Missing case_id in result.json.")
    for base_req in ("status", "sources", "uncertainty", "change_records", "plan_audits", "version_comparison"):
        if base_req not in result:
            g8_issues.append(f"Missing core field '{base_req}' in result.json.")
    for cf in contract_fields:
        if cf not in result or result[cf] is None:
            g8_issues.append(f"Missing or null output_contract field '{cf}' in result.json.")
    gates.append({"gate": "G8_output_contract_compliance", "pass": not g8_issues, "issues": g8_issues})

    overall_pass = all(g["pass"] for g in gates)
    return {
        "verified_at": utc_now_iso(),
        "overall_pass": overall_pass,
        "passed_count": sum(1 for g in gates if g["pass"]),
        "total_gates": len(gates),
        "gates": gates,
    }


def _write_sha256sums(output_dir: pathlib.Path, rel_files: List[str]) -> None:
    lines: List[str] = []
    for rel in sorted(rel_files):
        p = output_dir / rel
        if p.is_file():
            lines.append(f"{sha256_file(p)}  {rel}")
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def finalize(work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    state_path = work_dir / "engine_state.json"
    if not state_path.is_file():
        raise FileNotFoundError(f"Missing Stage 1 state: {state_path}")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    input_dir = pathlib.Path(state["input_dir"])
    result = state["early_result"]

    findings_path = work_dir / "audit_findings.json"
    findings: Optional[Dict[str, Any]] = None
    if findings_path.is_file():
        findings = json.loads(findings_path.read_text(encoding="utf-8"))

    result = _merge_stage2_findings(result, findings)

    # Re-sort ranking after Stage 2 updates
    rank_score = {"feasible": 0, "conditionally_feasible": 1, "insufficient_information": 2, "infeasible": 3}
    ranked = sorted(
        result["plan_audits"],
        key=lambda pa: (rank_score.get(pa["verdict"], 9), len(pa["blockers"]), len(pa["missing_information"]), pa["plan_id"]),
    )
    result["version_comparison"]["ranking"] = [
        {
            "rank": idx,
            "plan_id": pa["plan_id"],
            "plan_version": pa.get("plan_version", ""),
            "verdict": pa["verdict"],
            "action_bucket": pa.get("action_bucket", ""),
            "blocker_count": len(pa.get("blockers") or []),
            "condition_count": len(pa.get("conditions_for_proceeding") or []),
            "missing_count": len(pa.get("missing_information") or []),
        }
        for idx, pa in enumerate(ranked, 1)
    ]
    if not (findings and findings.get("recommended_plan_id_override")) and ranked:
        result["recommended_plan_id"] = ranked[0]["plan_id"]
        result["version_comparison"]["recommended_plan_id"] = ranked[0]["plan_id"]
    if not (findings and findings.get("overall_verdict_override")) and ranked:
        result["overall_verdict"] = ranked[0]["verdict"]

    # Write structured companion artifacts
    write_json(output_dir / "feasibility_checklist.json", {
        "case_id": result["case_id"],
        "plan_audits": [
            {
                "plan_id": pa["plan_id"],
                "plan_version": pa.get("plan_version"),
                "verdict": pa["verdict"],
                "action_bucket": pa.get("action_bucket"),
                "domain_checks": pa["domain_checks"],
            }
            for pa in result["plan_audits"]
        ],
    })
    _write_checklist_csv(output_dir / "feasibility_checklist.csv", result["plan_audits"])
    write_json(output_dir / "resource_budget_schedule.json", result["resource_budget_schedule"])
    write_json(output_dir / "version_comparison.json", result["version_comparison"])
    write_json(output_dir / "confirmation_and_escalation.json", result["confirmation_and_escalation"])
    (output_dir / "feasibility_report.md").write_text(_render_feasibility_report_md(result), encoding="utf-8")

    # Copy standalone replay verifier into /app/output/
    replay_src = SCRIPT_DIR / "replay_audit.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_audit.py")

    # Append finalization log entry
    append_jsonl(output_dir / "audit_log.jsonl", {
        "ts": utc_now_iso(),
        "event": "stage3_finalize",
        "case_id": result["case_id"],
        "findings_applied": bool(findings),
    })

    expected_artifacts = [
        "feasibility_checklist.json",
        "feasibility_checklist.csv",
        "resource_budget_schedule.json",
        "version_comparison.json",
        "confirmation_and_escalation.json",
        "feasibility_report.md",
        "audit_log.jsonl",
        "replay_audit.py",
    ]
    contract_fields = state.get("contract", {}).get("output_contract_fields") or []

    # Run 8 gates
    ver_report = run_eight_gates(result, input_dir, output_dir, contract_fields, expected_artifacts)
    result["verification"] = {
        "overall_pass": ver_report["overall_pass"],
        "passed_count": ver_report["passed_count"],
        "total_gates": ver_report["total_gates"],
        "verified_at": ver_report["verified_at"],
    }
    write_json(output_dir / "result.json", result)
    write_json(output_dir / "verification_report.json", ver_report)

    # Generate SHA256SUMS covering all final artifacts (excluding SHA256SUMS.txt itself)
    _write_sha256sums(output_dir, expected_artifacts + ["result.json", "verification_report.json"])
    return ver_report


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 3 finalize deliverables and execute 8 verification gates.")
    ap.add_argument("--work", required=True, help="Path to /app/work")
    ap.add_argument("--output", required=True, help="Path to /app/output")
    args = ap.parse_args()

    ver = finalize(pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps(ver, ensure_ascii=False, indent=2))
    return 0 if ver["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
