#!/usr/bin/env python3
"""Stage 1 Deterministic Research Methods & Statistical Audit Engine (challenge-9e7302fd).

Reads full scientific manuscripts and supplementary tables read-only from /input, runs:
1. Automated statcheck exact p-value recomputation (t, F, chi2, z, r) with rounding envelopes.
2. Confidence-interval (CI) ordering, estimate bracketing, symmetry, and p-value alignment checks.
3. Exact Decimal percentage/count (k/N = pct%) arithmetic verification.
4. Markdown/CSV/XLSX table total-row & percentage-sum verification.
5. Cross-section sample-size (N) extraction & flow audit.
6. Five-facet methodological reporting signal scan (strictly separating missing reporting
   from confirmed errors, and recording verified_consistent checks—never forcing defects!).

Writes early honest /app/output/result.json and /app/work/review_dossier.md.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
import os
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from review_common import (
    FIVE_FACETS,
    SIX_DIMENSIONS,
    append_jsonl,
    detect_available_tools,
    extract_document,
    parse_case_and_contract,
    segment_manuscript_sections,
    utc_now_iso,
    write_json,
)
from stat_math import (
    evaluate_ci_consistency,
    evaluate_percentage_consistency,
    evaluate_statcheck,
)


SCOPE_AND_BOUNDARY_NOTICE = (
    "Scope boundary: This audit evaluates research design, variable definitions, statistical methods, "
    "sample size/power, and results reporting strictly against the supplied manuscript and tables. "
    "It separates confirmed numeric/method errors from unreported details, reporting-norm gaps, "
    "advisory suggestions, and verified-consistent items without forcing defect verdicts or "
    "fabricating external data or editorial accept/reject decisions."
)


def _walk_input(input_dir: pathlib.Path) -> Tuple[List[pathlib.Path], List[Dict[str, Any]]]:
    files: List[pathlib.Path] = []
    excs: List[Dict[str, Any]] = []

    def on_err(err: OSError) -> None:
        excs.append({
            "error_code": "ERR_DIR_PERMISSION_DENIED" if isinstance(err, PermissionError) else "ERR_DIR_WALK",
            "path": str(getattr(err, "filename", "")),
            "detail": str(err),
        })

    for root, dirs, fnames in os.walk(input_dir, topdown=True, onerror=on_err, followlinks=False):
        dirs.sort()
        fnames.sort()
        rp = pathlib.Path(root)
        for fn in fnames:
            files.append(rp / fn)
    return files, excs


def _find_line_and_section(text: str, char_pos: int, sections: List[Dict[str, Any]]) -> Tuple[int, str]:
    line_no = text.count("\n", 0, char_pos) + 1
    sec_name = "preamble"
    for s in sections:
        if s["line_start"] <= line_no <= s["line_end"]:
            sec_name = s["section"]
            break
    return line_no, sec_name


def _scan_statcheck(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen = set()
    num_p = r"(?:(?:0?\.\d+|1\.0+)(?:[eE][+-]?\d+)?|\d+(?:\.\d+)?\s*(?:[×xX*]\s*10\s*\^?\s*[+-]?\d+|[eE][+-]?\d+))"
    p_tail = rf"[,;\s]+p\s*([=<>≤≥]=?)\s*({num_p})"
    signed_num = r"([+-−]?\d+(?:\.\d+)?)"
    pos_num = r"(\d+(?:\.\d+)?)"

    patterns = [
        ("t_paren", "t", re.compile(rf"\bt\s*\(\s*{pos_num}\s*\)\s*=\s*{signed_num}" + p_tail, re.IGNORECASE)),
        ("t_sep", "t", re.compile(rf"\bt\s*=\s*{signed_num}\s*[,;\s]+df\s*=\s*{pos_num}" + p_tail, re.IGNORECASE)),
        ("F_paren", "F", re.compile(rf"\bF\s*\(\s*{pos_num}\s*,\s*{pos_num}\s*\)\s*=\s*{pos_num}" + p_tail, re.IGNORECASE)),
        ("F_sep", "F", re.compile(rf"\bF\s*=\s*{pos_num}\s*[,;\s]+df\s*=\s*{pos_num}\s*,\s*{pos_num}" + p_tail, re.IGNORECASE)),
        ("chi2_paren", "chi2", re.compile(rf"(?:χ2|χ²|chi2|chi-square|chi\s*2)\s*\(\s*{pos_num}(?:\s*,\s*[Nn]\s*=\s*\d+)?\s*\)\s*=\s*{pos_num}" + p_tail, re.IGNORECASE)),
        ("chi2_sep", "chi2", re.compile(rf"(?:χ2|χ²|chi2|chi-square|chi\s*2)\s*=\s*{pos_num}\s*[,;\s]+df\s*=\s*{pos_num}" + p_tail, re.IGNORECASE)),
        ("z_std", "z", re.compile(rf"\bz\s*=\s*{signed_num}" + p_tail, re.IGNORECASE)),
        ("r_paren", "r", re.compile(rf"\br\s*\(\s*{pos_num}\s*\)\s*=\s*([+-−]?0?\.\d+)" + p_tail, re.IGNORECASE)),
    ]

    for tag, ttype, rx in patterns:
        for m in rx.finditer(text):
            quote = m.group(0).strip()
            line_no, sec = _find_line_and_section(text, m.start(), sections)
            try:
                if tag == "F_paren":
                    df1, df2, stat_s, p_op, p_s = float(m.group(1)), float(m.group(2)), m.group(3), m.group(4), m.group(5)
                elif tag == "F_sep":
                    stat_s, df1, df2, p_op, p_s = m.group(1), float(m.group(2)), float(m.group(3)), m.group(4), m.group(5)
                elif tag in ("t_sep", "chi2_sep"):
                    stat_s, df1, df2, p_op, p_s = m.group(1), float(m.group(2)), None, m.group(3), m.group(4)
                elif tag == "z_std":
                    df1, df2, stat_s, p_op, p_s = None, None, m.group(1), m.group(2), m.group(3)
                else:
                    df1, df2, stat_s, p_op, p_s = float(m.group(1)), None, m.group(2), m.group(3), m.group(4)
                stat_s = stat_s.replace("−", "-")
                p_op = p_op.replace("≤", "<=").replace("≥", ">=")
                dedup_key = (rel_path, line_no, ttype, stat_s, p_s)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                ev = evaluate_statcheck(ttype, stat_s, p_op, p_s, df1=df1, df2=df2)
                ev.update({
                    "source_file": rel_path,
                    "section": sec,
                    "locator": f"line:{line_no}",
                    "verbatim_quote": quote,
                })
                results.append(ev)
            except Exception:
                continue
    return results


def _scan_ci_checks(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen = set()
    num_s = r"([+-−]?\d+(?:\.\d+)?)"
    p_s_rx = r"(0?\.\d+|1\.0+|\d+(?:\.\d+)?[eE][+-]?\d+)"
    ci_patterns = [
        re.compile(
            rf"\b(OR|aOR|HR|aHR|RR|IRR|beta|β|MD|SMD|mean\s+difference|difference|estimate|effect)\s*[=:]\s*{num_s}\s*"
            rf"\(\s*95%\s*CI[:,\s]*{num_s}\s*(?:to|–|—|,|-)\s*{num_s}"
            rf"(?:[^)]{{0,45}}?\bp\s*([=<>≤≥]=?)\s*{p_s_rx})?[^)]*\)",
            re.IGNORECASE,
        ),
        re.compile(
            rf"\b(OR|aOR|HR|aHR|RR|IRR|beta|β|MD|SMD|mean\s+difference|difference|estimate|effect)\s*[=:]\s*{num_s}\s*"
            rf"[,;\s]*95%\s*CI[:\s]*\[\s*{num_s}\s*(?:to|–|—|,|-)\s*{num_s}\s*\]"
            rf"(?:[^.\n]{{0,35}}?\bp\s*([=<>≤≥]=?)\s*{p_s_rx})?",
            re.IGNORECASE,
        ),
    ]
    ratio_labels = {"or", "aor", "hr", "ahr", "rr", "irr"}
    for ci_rx in ci_patterns:
        for m in ci_rx.finditer(text):
            label, est_s, lo_s, hi_s, p_op, p_s = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
            est_f, lo_f, hi_f = float(est_s.replace("−", "-")), float(lo_s.replace("−", "-")), float(hi_s.replace("−", "-"))
            scale = "ratio" if label.lower() in ratio_labels else "linear"
            line_no, sec = _find_line_and_section(text, m.start(), sections)
            dkey = (rel_path, line_no, est_f, lo_f, hi_f)
            if dkey in seen:
                continue
            seen.add(dkey)
            try:
                ev = evaluate_ci_consistency(
                    est_f, lo_f, hi_f,
                    scale=scale,
                    p_value=float(p_s) if p_s else None,
                    p_op=(p_op or "=").replace("≤", "<=").replace("≥", ">="),
                )
                ev.update({
                    "metric_label": label,
                    "source_file": rel_path,
                    "section": sec,
                    "locator": f"line:{line_no}",
                    "verbatim_quote": m.group(0).strip(),
                })
                results.append(ev)
            except Exception:
                continue
    return results


def _scan_percentage_checks(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    # Match k/N (pct%) or k / N (pct %)
    pct_rx = re.compile(r"\b(\d+)\s*/\s*(\d+)\s*\(\s*(\d+(?:\.\d+)?)\s*%\s*\)")
    for m in pct_rx.finditer(text):
        k, n, pct_s = int(m.group(1)), int(m.group(2)), m.group(3)
        if n == 0 or n > 10000000:
            continue
        line_no, sec = _find_line_and_section(text, m.start(), sections)
        ev = evaluate_percentage_consistency(k, n, pct_s)
        ev.update({
            "source_file": rel_path,
            "section": sec,
            "locator": f"line:{line_no}",
            "verbatim_quote": m.group(0).strip(),
        })
        results.append(ev)
    return results


def _scan_table_totals(rel_path: str, text: str, tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Audit Markdown tables and CSV/XLSX tables for Total-row count conservation."""
    checks: List[Dict[str, Any]] = []

    def audit_rows(rows: List[List[str]], tbl_label: str) -> None:
        if len(rows) < 3:
            return
        headers = [h.strip() for h in rows[0]]
        total_row_idx = None
        for idx in range(1, len(rows)):
            first = rows[idx][0].strip().lower() if rows[idx] else ""
            if first in ("total", "sum", "all", "合计", "总计"):
                total_row_idx = idx
                break
        if total_row_idx is None or total_row_idx < 2:
            return
        total_row = rows[total_row_idx]
        for col_idx in range(1, min(len(headers), len(total_row))):
            tot_raw = total_row[col_idx].strip().replace(",", "").rstrip("%")
            try:
                declared_tot = Decimal(tot_raw)
            except InvalidOperation:
                continue
            col_vals: List[Decimal] = []
            all_num = True
            for r in rows[1:total_row_idx]:
                if col_idx >= len(r):
                    all_num = False
                    break
                cell = r[col_idx].strip().replace(",", "")
                # Extract leading count if "18 (36.0%)"
                m_cnt = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*(?:\([^)]*\))?$", cell)
                val_s = m_cnt.group(1) if m_cnt else cell.rstrip("%")
                try:
                    col_vals.append(Decimal(val_s))
                except InvalidOperation:
                    all_num = False
                    break
            if not all_num or len(col_vals) < 2:
                continue
            re_sum = sum(col_vals, Decimal("0"))
            diff = abs(re_sum - declared_tot)
            is_pct_col = "%" in total_row[col_idx] or "%" in headers[col_idx]
            tol = Decimal("0.5") if is_pct_col else Decimal("0.001")
            checks.append({
                "source_file": rel_path,
                "table": tbl_label,
                "column": headers[col_idx],
                "recomputed_sum": str(re_sum),
                "declared_total": str(declared_tot),
                "diff": str(diff),
                "consistent": diff <= tol,
                "verbatim_quote": " | ".join(total_row),
            })

    for tbl in tables:
        audit_rows(tbl.get("rows") or [], tbl.get("sheet", "table"))

    # Also parse Markdown pipe tables inside text
    lines = text.splitlines()
    i = 0
    t_idx = 0
    while i < len(lines):
        if "|" in lines[i] and i + 2 < len(lines) and re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]):
            t_idx += 1
            block = [lines[i]]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                block.append(lines[j])
                j += 1
            parsed_rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in block]
            audit_rows(parsed_rows, f"markdown_table_{t_idx}@line:{i+1}")
            i = j
        else:
            i += 1
    return checks


def _scan_sample_size_mentions(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    mentions: List[Dict[str, Any]] = []
    rx = re.compile(r"\b([Nn])\s*=\s*(\d{1,6})\b")
    for m in rx.finditer(text):
        line_no, sec = _find_line_and_section(text, m.start(), sections)
        # Grab surrounding snippet on the same line
        lstart = text.rfind("\n", 0, m.start()) + 1
        lend = text.find("\n", m.end())
        if lend == -1:
            lend = len(text)
        mentions.append({
            "symbol": m.group(1),
            "value": int(m.group(2)),
            "source_file": rel_path,
            "section": sec,
            "locator": f"line:{line_no}",
            "verbatim_quote": text[lstart:lend].strip()[:180],
        })
    return mentions[:60]


def _scan_method_reporting_signals(full_text: str) -> Dict[str, Dict[str, Any]]:
    low = full_text.lower()

    def hit(pats: List[str]) -> List[str]:
        return [p for p in pats if re.search(p, low)]

    return {
        "study_design": {
            "design_type_signals": hit([r"randomized", r"cohort", r"case-control", r"cross-sectional", r"observational", r"experimental", r"in vitro", r"in vivo", r"随机对照", r"队列研究", r"横断面"]),
            "control_blinding_signals": hit([r"control\s+group", r"placebo", r"sham", r"vehicle", r"blinded", r"double-blind", r"masking", r"randomiz", r"对照组", r"盲法"]),
            "endpoint_signals": hit([r"primary\s+outcome", r"primary\s+endpoint", r"hypothesis", r"pre-registered", r"clinicaltrials", r"主要终点", r"预设假设"]),
        },
        "variable_definitions": {
            "missing_data_signals": hit([r"missing\s+data", r"imputation", r"complete-case", r"listwise", r"locf", r"缺失值", r"插补"]),
            "covariate_coding_signals": hit([r"covariate", r"confound", r"cutoff", r"cut-off", r"threshold", r"categoriz", r"协变量", r"混杂", r"切点"]),
        },
        "statistical_methods": {
            "multiplicity_signals": hit([r"bonferroni", r"holm", r"benjamini", r"fdr", r"false\s+discovery", r"tukey", r"multiple\s+comparison", r"多重比较", r"多重检验"]),
            "assumption_sensitivity_signals": hit([r"normality", r"shapiro", r"levene", r"homoscedastic", r"proportional\s+hazards", r"sensitivity\s+analysis", r"mixed-effect", r"正态性", r"敏感性分析", r"混合效应"]),
            "software_signals": hit([r"\br\s+version", r"spss", r"stata", r"sas\b", r"python", r"scipy", r"statsmodels", r"graphpad", r"prism"]),
        },
        "sample_size_and_power": {
            "power_calc_signals": hit([r"power\s+calculation", r"sample\s+size\s+calculation", r"g\*power", r"80%\s+power", r"90%\s+power", r"statistical\s+power", r"样本量估算", r"检验效能", r"把握度"]),
            "attrition_signals": hit([r"excluded", r"dropout", r"attrition", r"lost\s+to\s+follow", r"intention-to-treat", r"per-protocol", r"失访", r"剔除"]),
        },
        "results_reporting": {
            "ci_effect_signals": hit([r"95%\s*ci", r"confidence\s+interval", r"cohen", r"hedges", r"odds\s+ratio", r"hazard\s+ratio", r"r\^?2", r"置信区间", r"效应量"]),
            "threshold_only_p_signals": hit([r"\bp\s*<\s*0\.05\b", r"\bp\s*>\s*0\.05\b", r"\bn\.s\.\b"]),
            "guideline_signals": hit([r"consort", r"strobe", r"prisma", r"arrive", r"stard", r"tripod"]),
        },
    }


def _build_initial_findings(
    statchecks: List[Dict[str, Any]],
    ci_checks: List[Dict[str, Any]],
    pct_checks: List[Dict[str, Any]],
    table_checks: List[Dict[str, Any]],
    signals: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    idx = 0

    def add_finding(**kw: Any) -> None:
        nonlocal idx
        idx += 1
        kw.setdefault("finding_id", f"F{idx:03d}")
        findings.append(kw)

    # 1. Statcheck findings (both confirmed errors AND verified_consistent items!)
    for sc in statchecks:
        ev = [{
            "source_file": sc["source_file"],
            "section": sc["section"],
            "locator": sc["locator"],
            "verbatim_quote": sc["verbatim_quote"],
        }]
        if sc["consistent"]:
            add_finding(
                facet="results_reporting",
                finding_type="verified_consistent",
                severity="none",
                title=f"Statcheck consistent: {sc['test_type']}={sc['stat_reported']} (recomputed p={sc['p_recomputed_two_tailed']})",
                evidence=ev,
                rationale=f"Recomputed two-tailed p={sc['p_recomputed_two_tailed']} (rounding envelope {sc['p_rounding_envelope']}) matches reported p {sc['p_operator']} {sc['p_reported']}.",
                revision_suggestion="No revision needed; numeric reporting is internally consistent.",
                check_ref="statcheck",
            )
        elif sc["one_tailed_match"]:
            add_finding(
                facet="results_reporting",
                finding_type="reporting_norm_gap",
                severity="minor",
                title=f"Possible unreported one-tailed p-value: {sc['verbatim_quote']}",
                evidence=ev,
                rationale=f"Reported p={sc['p_reported']} matches one-tailed recomputation ({sc['p_recomputed_one_tailed']}) rather than two-tailed ({sc['p_recomputed_two_tailed']}).",
                revision_suggestion="Explicitly state whether a one-tailed test was pre-specified and justified, or update to the two-tailed p-value.",
                check_ref="statcheck",
            )
        else:
            add_finding(
                facet="results_reporting",
                finding_type="confirmed_numeric_or_method_error",
                severity=sc["severity"],
                title=f"Statcheck p-value mismatch ({sc['verdict']}): {sc['verbatim_quote']}",
                evidence=ev,
                rationale=f"Exact two-tailed recomputation yields p={sc['p_recomputed_two_tailed']} (rounding envelope {sc['p_rounding_envelope']}), conflicting with reported p {sc['p_operator']} {sc['p_reported']}.",
                revision_suggestion="Re-run the statistical test on the source dataset and correct the test statistic, degrees of freedom, or p-value (and verify whether significance conclusions change).",
                check_ref="statcheck",
            )

    # 2. CI consistency findings
    for ci in ci_checks:
        ev = [{
            "source_file": ci["source_file"],
            "section": ci["section"],
            "locator": ci["locator"],
            "verbatim_quote": ci["verbatim_quote"],
        }]
        if ci["consistent"]:
            add_finding(
                facet="results_reporting",
                finding_type="verified_consistent",
                severity="none",
                title=f"CI consistent: {ci['metric_label']}={ci['estimate']} (CI {ci['ci']})",
                evidence=ev,
                rationale="Point estimate is bracketed by ordered CI bounds with compatible symmetry and p-value alignment.",
                revision_suggestion="No revision needed.",
                check_ref="ci_check",
            )
        else:
            for iss in ci["issues"]:
                is_hard = iss["code"] in ("CI_LOWER_EXCEEDS_UPPER", "CI_DOES_NOT_BRACKET_ESTIMATE", "CI_P_VALUE_CONTRADICTION")
                add_finding(
                    facet="results_reporting",
                    finding_type="confirmed_numeric_or_method_error" if is_hard else "needs_human_verification",
                    severity=iss["severity"] if is_hard else "none",
                    title=f"CI check ({iss['code']}): {ci['verbatim_quote'][:80]}",
                    evidence=ev,
                    rationale=iss["detail"],
                    revision_suggestion="Verify point estimate, confidence limits, transformation scale, and matching p-value directly against model output.",
                    check_ref="ci_check",
                )

    # 3. Percentage k/N consistency findings
    for pc in pct_checks:
        ev = [{
            "source_file": pc["source_file"],
            "section": pc["section"],
            "locator": pc["locator"],
            "verbatim_quote": pc["verbatim_quote"],
        }]
        if pc["consistent"]:
            add_finding(
                facet="results_reporting",
                finding_type="verified_consistent",
                severity="none",
                title=f"Percentage consistent: {pc['k']}/{pc['n']} = {pc['reported_pct']}%",
                evidence=ev,
                rationale=f"Exact Decimal {pc['k']}/{pc['n']}*100 = {pc['exact_pct']}% matches reported {pc['reported_pct']}% within rounding.",
                revision_suggestion="No revision needed.",
                check_ref="pct_check",
            )
        else:
            add_finding(
                facet="results_reporting",
                finding_type="confirmed_numeric_or_method_error",
                severity=pc["severity"],
                title=f"Percentage arithmetic mismatch: {pc['verbatim_quote']} (exact {pc['exact_pct']}%)",
                evidence=ev,
                rationale=f"{pc['k']}/{pc['n']} equals {pc['exact_pct']}%, differing from reported {pc['reported_pct']}% by {pc['abs_diff_pct_points']} percentage points.",
                revision_suggestion="Verify numerator, denominator (including whether missing cases were excluded), and correct the reported percentage.",
                check_ref="pct_check",
            )

    # 4. Table total checks
    for tc in table_checks:
        if not tc["consistent"]:
            add_finding(
                facet="results_reporting",
                finding_type="confirmed_numeric_or_method_error",
                severity="major",
                title=f"Table total mismatch in {tc['table']} ({tc['column']}): sum={tc['recomputed_sum']} vs Total={tc['declared_total']}",
                evidence=[{
                    "source_file": tc["source_file"],
                    "section": tc["table"],
                    "locator": tc["table"],
                    "verbatim_quote": tc["verbatim_quote"][:180],
                }],
                rationale=f"Column '{tc['column']}' values sum to {tc['recomputed_sum']}, contradicting declared Total {tc['declared_total']} (diff={tc['diff']}).",
                revision_suggestion="Reconcile subgroup counts/percentages with the reported table Total or add an explicit footnote if categories overlap or exclude missing values.",
                check_ref="table_total",
            )

    # 5. Reporting-absence signals (STRICTLY unreported_or_missing_evidence — NEVER confirmed_error!)
    if not signals["sample_size_and_power"]["power_calc_signals"]:
        add_finding(
            facet="sample_size_and_power",
            finding_type="unreported_or_missing_evidence",
            severity="major",
            title="A priori sample-size / power calculation basis not detected in manuscript text",
            evidence=[],
            rationale="Automated full-text scan found no explicit power calculation keywords (effect size, alpha, power, G*Power). Absence of reporting does NOT prove the sample size is invalid, but prevents verifying statistical power.",
            revision_suggestion="Confirm in Stage 2 whether sample size justification appears in a figure/supplement; if absent, ask authors to report the a priori sample size rationale or clarify that the study is exploratory.",
            check_ref="signal_scan",
        )
    if not signals["variable_definitions"]["missing_data_signals"]:
        add_finding(
            facet="variable_definitions",
            finding_type="unreported_or_missing_evidence",
            severity="minor",
            title="Missing-data handling strategy not explicitly detected",
            evidence=[],
            rationale="Full-text scan found no explicit mention of missing-data handling (complete-case, imputation, or confirmation of zero missingness).",
            revision_suggestion="Verify in Stage 2 whether dataset completeness is stated elsewhere; if unreported, ask authors to specify missingness counts and handling method.",
            check_ref="signal_scan",
        )
    if not signals["statistical_methods"]["multiplicity_signals"]:
        add_finding(
            facet="statistical_methods",
            finding_type="unreported_or_missing_evidence",
            severity="minor",
            title="Multiple-comparison correction not explicitly detected (confirm if multiple hypotheses tested)",
            evidence=[],
            rationale="No multiplicity-adjustment terms (Bonferroni, Holm, Benjamini-Hochberg, FDR, Tukey) detected. Applicability depends on whether multiple primary comparisons were conducted.",
            revision_suggestion="Confirm in Stage 2 whether multiple endpoints/pairwise tests were performed; if only one primary test was conducted, mark not applicable.",
            check_ref="signal_scan",
        )

    return findings


def _render_dossier(
    contract: Dict[str, Any],
    docs: List[Dict[str, Any]],
    statchecks: List[Dict[str, Any]],
    ci_checks: List[Dict[str, Any]],
    pct_checks: List[Dict[str, Any]],
    table_checks: List[Dict[str, Any]],
    n_mentions: List[Dict[str, Any]],
    signals: Dict[str, Dict[str, Any]],
    exceptions: List[Dict[str, Any]],
) -> str:
    lines: List[str] = [
        f"# Stage 2 Methods & Statistical Review Dossier — `{contract['case_id']}`",
        "",
        f"- **Generated (UTC)**: `{utc_now_iso()}`",
        f"- **Output Contract Fields**: `{contract['output_contract_fields']}`",
        f"- **Deterministic Checks Run**: statcheck=`{len(statchecks)}` | CI=`{len(ci_checks)}` | k/N pct=`{len(pct_checks)}` | table totals=`{len(table_checks)}` | N mentions=`{len(n_mentions)}`",
        "",
        "## 1. Input Inventory",
    ]
    for d in docs:
        lines.append(f"- `{d['rel_path']}` | parse=`{d['parse_status']}` | sha256=`{(d['sha256'] or '')[:12]}` | err=`{d['error_code']}`")
    if exceptions:
        lines.append("\n### Unreadable / Corrupt Input Exceptions")
        for ex in exceptions:
            lines.append(f"- **{ex.get('error_code')}** (`{ex.get('path')}`): {ex.get('detail')}")

    lines.append("\n## 2. Deterministic Numeric Verification Summary")
    for sc in statchecks:
        lines.append(f"- **[statcheck:{sc['verdict']}]** `{sc['source_file']}@{sc['locator']}` ({sc['section']}): `{sc['verbatim_quote']}` -> exact_p=`{sc['p_recomputed_two_tailed']}` (env=`{sc['p_rounding_envelope']}`)")
    for ci in ci_checks:
        st = "consistent" if ci["consistent"] else [i["code"] for i in ci["issues"]]
        lines.append(f"- **[CI:{st}]** `{ci['source_file']}@{ci['locator']}`: `{ci['verbatim_quote']}`")
    for pc in pct_checks:
        lines.append(f"- **[pct:{pc['code']}]** `{pc['source_file']}@{pc['locator']}`: `{pc['verbatim_quote']}` -> exact=`{pc['exact_pct']}%`")
    for tc in table_checks:
        lines.append(f"- **[table_total:consistent={tc['consistent']}]** `{tc['source_file']}@{tc['table']}` col `{tc['column']}`: sum=`{tc['recomputed_sum']}` vs declared=`{tc['declared_total']}`")

    lines.append("\n## 3. Sample Size (`N`/`n`) Mentions Across Sections")
    for nm in n_mentions[:25]:
        lines.append(f"- `{nm['source_file']}@{nm['locator']}` ({nm['section']}): `{nm['symbol']}={nm['value']}` — `{nm['verbatim_quote']}`")

    lines.append("\n## 4. Methodological Signal Presence")
    lines.append("```json")
    lines.append(json.dumps(signals, ensure_ascii=False, indent=2))
    lines.append("```")

    lines.extend([
        "",
        "## 5. Stage 2 Review Instructions & `/app/work/review_overrides.json` Schema",
        "Read `/input/case.json`, `/input/task.md`, and the actual full manuscript text. Never force planted defect verdicts if an aspect is genuinely sound—record `verified_consistent` with verbatim quotes! Strictly separate `confirmed_numeric_or_method_error` from `unreported_or_missing_evidence` and `reporting_norm_gap`.",
        "Use `python3 \"$SKILL_DIR/scripts/stat_verify_cli.py\"` for any ad-hoc `statcheck`, `ci`, `pct`, `grim`, `adjust` (Bonferroni/BH), or `power-n` calculations.",
        "Write grounded findings and any custom `output_contract` fields to `/app/work/review_overrides.json`:",
        "```json",
        json.dumps({
            "case_status_override": None,
            "executive_summary": "Grounded methodological and statistical audit summary.",
            "facet_assessments": [
                {
                    "facet": "study_design",
                    "status": "pass|issues_found|missing_evidence|needs_human_verification",
                    "summary": "Grounded assessment..."
                }
            ],
            "replace_signal_findings": True,
            "findings": [
                {
                    "finding_id": "M001",
                    "facet": "study_design",
                    "finding_type": "verified_consistent",
                    "severity": "none",
                    "title": "Concise finding title",
                    "evidence": [
                        {"source_file": "paper.md", "section": "Methods", "locator": "line:24", "verbatim_quote": "exact quote from manuscript"}
                    ],
                    "rationale": "Exact methodological/statistical rationale.",
                    "revision_suggestion": "Actionable author revision or 'No revision needed.'"
                }
            ],
            "custom_output_contract_fields": {},
            "uncertainty": [],
            "change_records": [{"stage": "stage2_semantic_review", "description": "..."}]
        }, ensure_ascii=False, indent=2),
        "```",
    ])
    return "\n".join(lines) + "\n"


def run_engine(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "audit_log.jsonl"
    if log_path.exists():
        log_path.unlink()

    tools = detect_available_tools()
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "engine_start", "input_dir": str(input_dir), "tools": tools})

    contract = parse_case_and_contract(input_dir)
    all_files, dir_excs = _walk_input(input_dir)
    docs: List[Dict[str, Any]] = []
    file_excs: List[Dict[str, Any]] = list(dir_excs)

    all_statchecks: List[Dict[str, Any]] = []
    all_ci: List[Dict[str, Any]] = []
    all_pct: List[Dict[str, Any]] = []
    all_tables: List[Dict[str, Any]] = []
    all_n: List[Dict[str, Any]] = []
    manuscript_texts: List[str] = []

    for fp in all_files:
        rel = fp.relative_to(input_dir).as_posix()
        doc = extract_document(fp, rel)
        docs.append(doc)
        if doc["error_code"]:
            file_excs.append({
                "error_code": doc["error_code"],
                "path": rel,
                "detail": doc["error_detail"] or doc["parse_status"],
            })
        if doc["parse_status"] == "ok" and rel not in ("case.json", "task.md"):
            secs = segment_manuscript_sections(doc["text"])
            manuscript_texts.append(doc["text"])
            all_statchecks.extend(_scan_statcheck(rel, doc["text"], secs))
            all_ci.extend(_scan_ci_checks(rel, doc["text"], secs))
            all_pct.extend(_scan_percentage_checks(rel, doc["text"], secs))
            all_tables.extend(_scan_table_totals(rel, doc["text"], doc["tables"]))
            all_n.extend(_scan_sample_size_mentions(rel, doc["text"], secs))

    # If no standalone manuscript files exist, also scan embedded manuscript text in case.json
    if not manuscript_texts and isinstance(contract["case_json"], dict):
        cj = contract["case_json"]
        for k in ("manuscript", "paper_text", "text", "article", "content"):
            if isinstance(cj.get(k), str) and len(cj[k]) > 50:
                secs = segment_manuscript_sections(cj[k])
                manuscript_texts.append(cj[k])
                all_statchecks.extend(_scan_statcheck("case.json", cj[k], secs))
                all_ci.extend(_scan_ci_checks("case.json", cj[k], secs))
                all_pct.extend(_scan_percentage_checks("case.json", cj[k], secs))
                all_tables.extend(_scan_table_totals("case.json", cj[k], []))
                all_n.extend(_scan_sample_size_mentions("case.json", cj[k], secs))

    combined_text = "\n\n".join(manuscript_texts)
    signals = _scan_method_reporting_signals(combined_text)
    initial_findings = _build_initial_findings(all_statchecks, all_ci, all_pct, all_tables, signals)
    unreadable_docs = [d for d in docs if d["parse_status"] in ("unreadable", "error", "scanned_or_no_text")]

    facet_assessments = [
        {
            "facet": fid,
            "facet_zh": fzh,
            "status": (
                "issues_found" if any(f["facet"] == fid and f["finding_type"] == "confirmed_numeric_or_method_error" for f in initial_findings)
                else "missing_evidence" if any(f["facet"] == fid and f["finding_type"] == "unreported_or_missing_evidence" for f in initial_findings)
                else "needs_human_verification"
            ),
            "summary": f"Provisional Stage 1 scan for {fzh}; awaiting Stage 2 full-text semantic verification.",
        }
        for fid, fzh in FIVE_FACETS
    ]

    six_dim_cov = {
        dim_id: {
            "dimension_zh": dim_zh,
            "applicable": dim_id in ("method_design", "statistical_reporting", "factual_verification", "academic_norms"),
            "status": "in_progress" if dim_id in ("method_design", "statistical_reporting", "factual_verification", "academic_norms") else "secondary_scope_check",
            "note": "Evaluated via core 5 methodological/statistical facets." if dim_id in ("method_design", "statistical_reporting", "factual_verification", "academic_norms") else "Checked only where directly tied to study design, sample-size references, or statistical claims.",
        }
        for dim_id, dim_zh in SIX_DIMENSIONS
    }

    early_result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": "partial",
        "scope_and_boundary_notice": SCOPE_AND_BOUNDARY_NOTICE,
        "summary": {
            "stage": "stage1_deterministic_checkpoint",
            "input_files_discovered": len(docs),
            "unreadable_or_corrupt_files": len(unreadable_docs),
            "statcheck_count": len(all_statchecks),
            "ci_checks_count": len(all_ci),
            "percentage_checks_count": len(all_pct),
            "table_total_checks_count": len(all_tables),
            "findings_count": len(initial_findings),
        },
        "facet_assessments": facet_assessments,
        "six_dimension_coverage": six_dim_cov,
        "findings": initial_findings,
        "statistical_verification": {
            "statcheck_checks": all_statchecks,
            "ci_checks": all_ci,
            "percentage_checks": all_pct,
            "table_total_checks": all_tables,
            "sample_size_mentions": all_n,
            "reporting_signals": signals,
        },
        "sources": [
            {"source_file": d["rel_path"], "sha256": d["sha256"], "parse_status": d["parse_status"], "error_code": d["error_code"]}
            for d in docs
        ],
        "uncertainty": [
            {"item": "stage2_pending", "reason": "Full-text design, variable coding, and causal-claim review pending Stage 2.", "impact": "Provisional findings only."}
        ] + [
            {"item": ex["path"], "reason": f"{ex['error_code']}: {ex['detail']}", "impact": "Unreadable material cannot be verified."}
            for ex in file_excs
        ],
        "change_records": [
            {"ts": utc_now_iso(), "stage": "stage1_deterministic_engine", "description": f"Parsed {len(docs)} input files and ran deterministic statistical verifiers."}
        ],
        "verification": {"overall_pass": False, "note": "Pending Stage 3 finalize_and_verify.py"},
    }
    custom_scaffold: Dict[str, Any] = {}
    for cf in contract["output_contract_fields"]:
        if cf not in early_result:
            early_result[cf] = None
            custom_scaffold[cf] = f"TODO: populate {cf} grounded in actual manuscript"

    review_template = {
        "case_status_override": "partial" if unreadable_docs else "completed",
        "executive_summary": "TODO: concise grounded synthesis across all 5 methodological and statistical facets.",
        "facet_assessments": facet_assessments,
        "replace_signal_findings": False,
        "findings": [],
        "custom_output_contract_fields": custom_scaffold,
        "uncertainty": [
            {"item": ex["path"], "reason": f"{ex['error_code']}: {ex['detail']}", "impact": "Unreadable material"}
            for ex in file_excs
        ],
        "change_records": [{"stage": "stage2_semantic_review", "description": "Completed full-text methodological and statistical verification."}],
    }

    engine_state = {
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools": tools,
        "contract": {k: v for k, v in contract.items() if k != "task_md_text"},
        "file_exceptions": file_excs,
        "early_result": early_result,
    }
    write_json(work_dir / "engine_state.json", engine_state)
    write_json(work_dir / "review_overrides_template.json", review_template)
    write_json(output_dir / "result.json", early_result)
    (work_dir / "review_dossier.md").write_text(
        _render_dossier(contract, docs, all_statchecks, all_ci, all_pct, all_tables, all_n, signals, file_excs),
        encoding="utf-8",
    )
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "stage1_complete", "case_id": contract["case_id"], "findings": len(initial_findings)})
    return engine_state


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 1 deterministic methods & statistical audit engine.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    st = run_engine(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps({
        "status": "stage1_ok",
        "case_id": st["contract"]["case_id"],
        "summary": st["early_result"]["summary"],
        "dossier": str(pathlib.Path(args.work) / "review_dossier.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
