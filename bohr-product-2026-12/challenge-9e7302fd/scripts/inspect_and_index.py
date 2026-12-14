#!/usr/bin/env python3
"""Step 1 Read-Only Manuscript Inspector, Evidence Indexer & Precision Statistical Screener (v3.1)
for methods-stats-auditor (challenge-9e7302fd).

v3.1 hardening:
- Scientific-notation-first shared `NUM_P_RX` with complete-token lookahead so `p = 1.0 × 10^-4`
  and `p = 1.0e-4` are NEVER truncated to `1.0`.
- Suffix/parenthesized interaction-p guard inspecting from `m.end(7)` + capture-offset quote trimming
  so `OR = 2 (95% CI 1.4–2.85, p = .70 for interaction)` is NEVER misbound to main-effect CI.
- Clause-bounded sidedness detection (never bleeds across sentence/semicolon boundaries).
- Domain-error-safe brief rendering (handles `z=2, p=2e0` without KeyError).
- Zero-denominator k/0 percentage detection, pooled-percentage & accumulated-rounding table guards.
- Tracks mixed scanned PDF pages (`partial_scanned_pages`) and zero-byte manuscripts in `unreadable_count`.
- Non-destructive rerun protection: will NOT overwrite an already authored `/app/output/result.json`
  unless `--force-reset` is explicitly passed.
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

from contract_core import build_early_partial_checkpoint, parse_native_contract, scan_placeholders
from review_common import (
    FIVE_FACETS,
    SIX_DIMENSIONS,
    append_jsonl,
    build_evidence_index,
    detect_available_tools,
    extract_document,
    segment_manuscript_sections,
    utc_now_iso,
    write_json,
)
from stat_math import (
    evaluate_ci_consistency,
    evaluate_percentage_consistency,
    evaluate_statcheck,
    parse_sci_number,
)


SCOPE_AND_BOUNDARY_NOTICE = (
    "Scope boundary: This review evaluates research design, variable definitions, statistical methods, "
    "sample size/power, and results reporting strictly against the supplied manuscript and tables. "
    "Automated screening items are provisional candidates requiring full-text confirmation; confirmed "
    "errors are separated from unreported details, reporting-norm gaps, advisory suggestions, and "
    "verified-consistent checks without forcing defect verdicts or fabricating external data."
)

# Scientific-notation-first shared p-value token (complete token boundary: never truncates 1.0x10^-4 -> 1.0!)
_SUP = r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+"
_EXP = rf"(?:\s*\^\s*(?:\(\s*[+-−]?\d+\s*\)|\{{\s*[+-−]?\d+\s*\}}|[+-−]?\d+)|[+-−]\d+|{_SUP})"
SCI_NUM_RX = (
    rf"(?:\d+(?:\.\d+)?\s*[×xX*·]\s*10{_EXP}"
    rf"|\d+(?:\.\d+)?[eE][+-−]?\d+"
    rf"|10{_EXP})"
)
DEC_P_RX = r"(?:0?\.\d+|1\.0+)(?![0-9eE×xX*·\^])"
NUM_P_RX = rf"(?:{SCI_NUM_RX}|{DEC_P_RX})"

# Qualifiers indicating a nearby p-value belongs to a DIFFERENT test than the preceding CI
NON_DIRECT_P_QUALIFIERS = re.compile(
    r"\b(?:interaction|trend|heterogeneity|overall|omnibus|anova|global|subgroup|sensitivity|"
    r"adjusted|unadjusted|crude|multivariable|versus|vs\.?|while|whereas|however|although|"
    r"compared|difference|contrast|between|for\s+(?:the\s+)?trend|for\s+(?:the\s+)?interaction|"
    r"p[-_ ]?int|p[-_ ]?trend|and|but|or|with|after|before|in\s+the)\b|交互|趋势|异质性|相比|组间",
    re.IGNORECASE,
)

POST_P_QUALIFIERS = re.compile(
    r"^\s*(?:\(?\s*(?:for\s+(?:the\s+|a\s+|an\s+)?)?(?:interaction|trend|heterogeneity|difference|"
    r"non[- ]?inferiority|equivalence|overall|omnibus|between[- ]?groups?|subgroup|homogeneity)\b|"
    r"\(?\s*(?:交互|趋势|异质性))",
    re.IGNORECASE,
)

NON_ADDITIVE_COL_RX = re.compile(
    r"\b(?:mean|avg|average|median|sd|s\.d\.|se|sem|iqr|min|max|range|age|bmi|height|weight|"
    r"score|index|rate|ratio|or|aor|hr|ahr|rr|irr|beta|coef|slope|corr|r2|auc|roc|icc|kappa|"
    r"p[- ]?val(?:ue)?|p|q[- ]?val(?:ue)?|fdr|ci|95%|temp|conc|dose|time|duration|follow[- ]?up|"
    r"years?|months?|days?|hours?|mg|ml|mmhg|mmol)\b|均值|平均|中位|标准差|年龄|评分|指数|比值|系数|概率",
    re.IGNORECASE,
)

ADDITIVE_COL_HINT_RX = re.compile(
    r"\b(?:n|count|counts|cases|events|subjects?|patients?|participants?|samples?|freq(?:uency)?|"
    r"number|total|%|pct|percent(?:age)?|proportion|share)\b|人数|例数|频数|数量|计数|百分比|占比",
    re.IGNORECASE,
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


def _clause_around(text: str, start: int, end: int) -> str:
    """Return ONLY the local test phrase around [start, end], isolated from adjacent tests and clauses."""
    lo = max(0, start - 60)
    hi = min(len(text), end + 60)
    left_part = text[lo:start]
    right_part = text[end:hi]
    # Stop at sentence/semicolon/newline OR another adjacent statistical test token!
    test_sep = r"(?:[;\n]|\.\s+|\b(?:t\s*\(|F\s*\(|z\s*=|r\s*\(|chi2|χ2|χ²)\b)"
    m_l = list(re.finditer(test_sep, left_part, flags=re.IGNORECASE))
    if m_l:
        left_part = left_part[m_l[-1].end():]
    # Also stop at comma if left/right has a different p-value before/after comma
    m_lp = list(re.finditer(r"\bp\s*[=<>≤≥]", left_part, flags=re.IGNORECASE))
    if m_lp:
        left_part = left_part[m_lp[-1].end():]
    m_r = re.search(test_sep, right_part, flags=re.IGNORECASE)
    if m_r:
        right_part = right_part[:m_r.start()]
    return left_part + text[start:end] + right_part


def _scan_statcheck(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    seen = set()
    p_tail = rf"[,;\s]+p\s*([=<>≤≥]=?)\s*({NUM_P_RX})"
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

                dedup_key = (rel_path, m.start(), m.end(), ttype, df1, df2, stat_s, p_op, p_s)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)

                # Clause-bounded sidedness check (never leaks across semicolons or separate sentences!)
                clause = _clause_around(text, m.start(), m.end())
                has_two = bool(re.search(r"\b(?:two[- ]?tailed|two[- ]?sided)\b|双尾|双侧", clause, re.IGNORECASE))
                has_one = bool(re.search(r"\b(?:one[- ]?tailed|one[- ]?sided)\b|单尾|单侧", clause, re.IGNORECASE))
                tailed = "one" if (has_one and not has_two) else "two"

                ev = evaluate_statcheck(ttype, stat_s, p_op, p_s, df1=df1, df2=df2, tailed=tailed)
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

    # Group 1=label, 2=est, 3=lo, 4=hi, 5=gap_before_p, 6=p_op, 7=p_val (scientific-first!)
    ci_patterns = [
        ("paren", re.compile(
            rf"\b(OR|aOR|HR|aHR|RR|IRR|beta|β|MD|SMD|mean\s+difference|difference|estimate|effect)\s*[=:]\s*{num_s}\s*"
            rf"\(\s*95%\s*CI[:,\s]*{num_s}\s*(?:to|–|—|,|-)\s*{num_s}"
            rf"(?:([^)]{{0,45}}?)\bp\s*([=<>≤≥]=?)\s*({NUM_P_RX}))?[^)]*\)",
            re.IGNORECASE,
        )),
        ("bracket", re.compile(
            rf"\b(OR|aOR|HR|aHR|RR|IRR|beta|β|MD|SMD|mean\s+difference|difference|estimate|effect)\s*[=:]\s*{num_s}\s*"
            rf"[,;\s]*95%\s*CI[:\s]*\[\s*{num_s}\s*(?:to|–|—|,|-)\s*{num_s}\s*\]"
            rf"(?:([^.\n]{{0,40}}?)\bp\s*([=<>≤≥]=?)\s*({NUM_P_RX}))?",
            re.IGNORECASE,
        )),
    ]
    ratio_labels = {"or", "aor", "hr", "ahr", "rr", "irr"}
    for kind, ci_rx in ci_patterns:
        for m in ci_rx.finditer(text):
            label, est_s, lo_s, hi_s, gap_txt, p_op, p_s = (
                m.group(1), m.group(2), m.group(3), m.group(4),
                m.group(5) or "", m.group(6), m.group(7),
            )
            est_f = float(est_s.replace("−", "-"))
            lo_f = float(lo_s.replace("−", "-"))
            hi_f = float(hi_s.replace("−", "-"))
            scale = "ratio" if label.lower() in ratio_labels else "linear"
            line_no, sec = _find_line_and_section(text, m.start(), sections)
            dkey = (rel_path, line_no, m.start(), est_f, lo_f, hi_f)
            if dkey in seen:
                continue
            seen.add(dkey)

            bound_p_val: Optional[float] = None
            bound_p_op = "="
            p_conf = "direct"
            if p_s is not None and m.end(7) != -1:
                gap_stripped = gap_txt.strip()
                has_pre_qual = bool(NON_DIRECT_P_QUALIFIERS.search(gap_stripped))
                # CRITICAL FIX (v3.1): Inspect strictly from m.end(7) (right after captured p_s!),
                # NOT m.end(), which had already consumed "for interaction)" inside paren regex!
                after_p = text[m.end(7):min(len(text), m.end(7) + 45)]
                has_post_qual = bool(POST_P_QUALIFIERS.search(after_p))
                non_punct_gap = re.sub(r"[,;:\s()\[\]]+", "", gap_stripped)
                if has_pre_qual or has_post_qual:
                    bound_p_val = None
                else:
                    try:
                        bound_p_val, _ = parse_sci_number(p_s)
                        bound_p_op = (p_op or "=").replace("≤", "<=").replace("≥", ">=")
                        p_conf = "direct" if len(non_punct_gap) == 0 else "unverified_context"
                    except Exception:
                        bound_p_val = None

            # Use exact capture offsets to keep a clean verbatim quote belonging strictly to the CI (and bound p)
            if bound_p_val is None and p_s is not None:
                raw_quote = text[m.start():m.end(4)].strip()
                if kind == "bracket":
                    # Include closing bracket if present immediately after group 4
                    tail_br = text[m.end(4):min(len(text), m.end(4) + 3)]
                    if "]" in tail_br:
                        raw_quote = text[m.start():m.end(4) + tail_br.index("]") + 1].strip()
            else:
                raw_quote = m.group(0).strip()

            try:
                ev = evaluate_ci_consistency(
                    est_f, lo_f, hi_f,
                    scale=scale,
                    p_value=bound_p_val,
                    p_op=bound_p_op,
                    p_binding_confidence=p_conf,
                )
                ev.update({
                    "metric_label": label,
                    "source_file": rel_path,
                    "section": sec,
                    "locator": f"line:{line_no}",
                    "verbatim_quote": raw_quote,
                })
                results.append(ev)
            except Exception:
                continue
    return results


def _scan_percentage_checks(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    pct_rx = re.compile(r"\b(\d+)\s*/\s*(\d+)\s*\(\s*(\d+(?:\.\d+)?)\s*%\s*\)")
    for m in pct_rx.finditer(text):
        k, n, pct_s = int(m.group(1)), int(m.group(2)), m.group(3)
        if n > 10_000_000:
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


def _count_cell_decimals(cell: str) -> int:
    m = re.match(r"^[+-]?\d+(?:\.(\d+))?", cell.strip().replace(",", ""))
    return len(m.group(1)) if (m and m.group(1)) else 0


def _is_column_additive(header: str, data_cells: List[str], total_cell: str) -> Tuple[bool, str]:
    if NON_ADDITIVE_COL_RX.search(header):
        return False, f"non_additive_header:{header}"
    if any("±" in c or "+/-" in c or "–" in c or "[" in c for c in data_cells + [total_cell]):
        return False, "summary_dispersion_cell"
    is_pct = (
        "%" in total_cell
        or "%" in header
        or any("%" in c for c in data_cells)
        or bool(re.search(r"\b(?:pct|percent(?:age)?|proportion|share)\b|百分比|占比", header, re.IGNORECASE))
    )
    if is_pct:
        try:
            nums = [Decimal(re.match(r"^([+-]?\d+(?:\.\d+)?)", c.strip().replace(",", "")).group(1)) for c in data_cells]  # type: ignore
            tot_num = Decimal(re.match(r"^([+-]?\d+(?:\.\d+)?)", total_cell.strip().replace(",", "")).group(1))  # type: ignore
            if min(nums) <= tot_num <= max(nums) and sum(nums) > tot_num:
                return False, "pooled_percentage_within_min_max"
        except Exception:
            return False, "unparseable_pct_column"
        return True, "additive_percentage_column"
    if ADDITIVE_COL_HINT_RX.search(header):
        return True, "explicit_count_header"
    int_like = all(re.match(r"^\d[\d,]*(?:\s*\([^)]*\))?$", c.strip()) for c in data_cells + [total_cell])
    if int_like:
        try:
            nums = [Decimal(re.match(r"^(\d[\d,]*)", c.strip()).group(1).replace(",", "")) for c in data_cells]  # type: ignore
            tot_num = Decimal(re.match(r"^(\d[\d,]*)", total_cell.strip()).group(1).replace(",", ""))  # type: ignore
            if min(nums) <= tot_num <= max(nums) and len(nums) >= 2 and sum(nums) > tot_num:
                return False, "total_within_min_max_likely_average"
        except Exception:
            pass
        return True, "pure_integer_counts"
    return False, "non_integer_unconfirmed_additivity"


def _scan_table_totals(rel_path: str, text: str, tables: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []

    def audit_rows(
        rows: List[List[str]],
        tbl_label: str,
        row_numbers: Optional[List[int]] = None,
        raw_lines: Optional[List[str]] = None,
    ) -> None:
        if len(rows) < 3:
            return
        headers = [h.strip() for h in rows[0]]
        total_row_idx = None
        for idx in range(1, len(rows)):
            first = rows[idx][0].strip().lower() if rows[idx] else ""
            if first in ("total", "sum", "all", "overall", "合计", "总计"):
                total_row_idx = idx
                break
        if total_row_idx is None or total_row_idx < 2:
            return
        total_row = rows[total_row_idx]
        phys_row = row_numbers[total_row_idx] if row_numbers and total_row_idx < len(row_numbers) else (total_row_idx + 1)
        raw_quote = raw_lines[total_row_idx].strip() if raw_lines and total_row_idx < len(raw_lines) else " | ".join(total_row)

        for col_idx in range(1, min(len(headers), len(total_row))):
            col_cells = [r[col_idx].strip() for r in rows[1:total_row_idx] if col_idx < len(r)]
            if len(col_cells) < 2:
                continue
            tot_cell = total_row[col_idx].strip()
            is_add, add_reason = _is_column_additive(headers[col_idx], col_cells, tot_cell)
            if not is_add:
                continue

            tot_raw = tot_cell.replace(",", "")
            m_tot = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*(?:\([^)]*\))?%?$", tot_raw)
            if not m_tot:
                continue
            try:
                declared_tot = Decimal(m_tot.group(1))
            except InvalidOperation:
                continue

            col_vals: List[Decimal] = []
            decs: List[int] = []
            all_num = True
            for cell in col_cells:
                c_clean = cell.replace(",", "")
                m_cnt = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*(?:\([^)]*\))?%?$", c_clean)
                if not m_cnt:
                    all_num = False
                    break
                try:
                    col_vals.append(Decimal(m_cnt.group(1)))
                    decs.append(_count_cell_decimals(m_cnt.group(1)))
                except InvalidOperation:
                    all_num = False
                    break
            if not all_num or len(col_vals) < 2:
                continue

            re_sum = sum(col_vals, Decimal("0"))
            diff = abs(re_sum - declared_tot)
            is_pct_col = (
                "%" in tot_cell
                or "%" in headers[col_idx]
                or any("%" in c for c in col_cells)
                or bool(re.search(r"\b(?:pct|percent(?:age)?|proportion|share)\b|百分比|占比", headers[col_idx], re.IGNORECASE))
            )
            if is_pct_col:
                # Precision-aware accumulated half-ULP rounding tolerance across k rows:
                # integer % (33+33+33=99 vs 100) -> 0.5*3 = 1.5; 2-dec % (33.30*3=99.90 vs 100.00) -> 0.005*3 = 0.015 (catches 0.10 error!)
                min_dec = min(decs) if decs else 0
                tol = Decimal("0.5") * Decimal(len(col_vals)) * (Decimal("10") ** (-min_dec)) + Decimal("0.0001")
            else:
                tol = Decimal("0.001")
            consistent = diff <= tol
            checks.append({
                "source_file": rel_path,
                "table": tbl_label,
                "locator": f"{tbl_label}:row:{phys_row}",
                "column": headers[col_idx],
                "additivity_basis": add_reason,
                "recomputed_sum": str(re_sum),
                "declared_total": str(declared_tot),
                "diff": str(diff),
                "tolerance_used": str(tol),
                "consistent": consistent,
                "classification": "verified" if consistent else "contradiction",
                "verbatim_quote": raw_quote[:200],
            })

    for tbl in tables:
        audit_rows(
            tbl.get("rows") or [],
            tbl.get("sheet", "table"),
            row_numbers=tbl.get("row_numbers"),
            raw_lines=tbl.get("raw_lines"),
        )

    lines = text.splitlines()
    i = 0
    t_idx = 0
    while i < len(lines):
        if "|" in lines[i] and i + 2 < len(lines) and re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[i + 1]):
            t_idx += 1
            block_raw = [lines[i]]
            block_lno = [i + 1]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                block_raw.append(lines[j])
                block_lno.append(j + 1)
                j += 1
            parsed_rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in block_raw]
            audit_rows(parsed_rows, f"markdown_table_{t_idx}", row_numbers=block_lno, raw_lines=block_raw)
            i = j
        else:
            i += 1
    return checks


def _scan_sample_size_mentions(rel_path: str, text: str, sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    mentions: List[Dict[str, Any]] = []
    rx = re.compile(r"\b([Nn])\s*=\s*(\d{1,6})\b")
    for m in rx.finditer(text):
        line_no, sec = _find_line_and_section(text, m.start(), sections)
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


def _scan_reporting_cues(full_text: str) -> Dict[str, Dict[str, bool]]:
    low = full_text.lower()

    def present(pats: List[str]) -> bool:
        return any(re.search(p, low) for p in pats)

    return {
        "study_design": {
            "design_term_seen": present([r"randomized", r"cohort", r"case-control", r"cross-sectional", r"observational", r"experimental", r"随机对照", r"队列", r"横断面"]),
            "control_or_blinding_seen": present([r"control\s+group", r"placebo", r"sham", r"vehicle", r"blinded", r"double-blind", r"masking", r"randomiz", r"对照", r"盲法"]),
            "primary_endpoint_or_reg_seen": present([r"primary\s+outcome", r"primary\s+endpoint", r"pre-?registered", r"clinicaltrials", r"主要终点", r"注册"]),
        },
        "variable_definitions": {
            "missing_data_term_seen": present([r"missing\s+data", r"imputation", r"complete-?case", r"listwise", r"no\s+missing", r"缺失", r"插补"]),
            "covariate_or_cutoff_seen": present([r"covariate", r"confound", r"cut-?off", r"threshold", r"categoriz", r"协变量", r"混杂", r"切点"]),
        },
        "statistical_methods": {
            "multiplicity_term_seen": present([r"bonferroni", r"holm", r"benjamini", r"\bfdr\b", r"false\s+discovery", r"tukey", r"multiple\s+comparison", r"多重比较", r"多重检验"]),
            "assumption_or_sensitivity_seen": present([r"normality", r"shapiro", r"levene", r"homoscedastic", r"proportional\s+hazards", r"sensitivity\s+analysis", r"mixed-?effect", r"正态", r"敏感性分析", r"混合效应"]),
            "software_seen": present([r"\br\s+version", r"spss", r"stata", r"\bsas\b", r"python", r"scipy", r"statsmodels", r"graphpad", r"prism"]),
        },
        "sample_size_and_power": {
            "power_calc_term_seen": present([r"power\s+calculation", r"sample\s+size\s+calculation", r"g\*power", r"80%\s+power", r"90%\s+power", r"statistical\s+power", r"样本量估算", r"检验效能", r"把握度"]),
            "attrition_or_itt_seen": present([r"excluded", r"dropout", r"attrition", r"lost\s+to\s+follow", r"intention-to-treat", r"per-protocol", r"失访", r"剔除"]),
        },
        "results_reporting": {
            "ci_or_effect_size_seen": present([r"95%\s*ci", r"confidence\s+interval", r"cohen", r"hedges", r"odds\s+ratio", r"hazard\s+ratio", r"置信区间", r"效应量"]),
            "threshold_only_p_seen": present([r"\bp\s*<\s*0\.05\b", r"\bp\s*>\s*0\.05\b", r"\bn\.s\.\b"]),
            "reporting_guideline_seen": present([r"consort", r"strobe", r"prisma", r"arrive", r"stard", r"tripod"]),
        },
    }


def _render_compact_brief(
    contract: Dict[str, Any],
    docs: List[Dict[str, Any]],
    evidence_cards: List[Dict[str, Any]],
    statchecks: List[Dict[str, Any]],
    ci_checks: List[Dict[str, Any]],
    pct_checks: List[Dict[str, Any]],
    table_checks: List[Dict[str, Any]],
    n_mentions: List[Dict[str, Any]],
    cues: Dict[str, Dict[str, bool]],
    exceptions: List[Dict[str, Any]],
) -> str:
    sc_contra = [x for x in statchecks if x["classification"] == "contradiction"]
    sc_ambig = [x for x in statchecks if x["classification"] == "ambiguous"]
    sc_ver = [x for x in statchecks if x["classification"] == "verified"]

    ci_contra = [x for x in ci_checks if x["classification"] == "contradiction"]
    ci_ambig = [x for x in ci_checks if x["classification"] == "ambiguous"]
    ci_ver = [x for x in ci_checks if x["classification"] == "verified"]

    pct_contra = [x for x in pct_checks if x["classification"] == "contradiction"]
    pct_ver = [x for x in pct_checks if x["classification"] == "verified"]

    tbl_contra = [x for x in table_checks if x["classification"] == "contradiction"]
    tbl_ver = [x for x in table_checks if x["classification"] == "verified"]

    lines: List[str] = [
        f"# Review Brief — `{contract['case_id']}` (v3.1)",
        "",
        "## 1. Native Output Contract (Authoritative for `/app/output/result.json`)",
        f"- **Case ID**: `{contract['case_id']}`",
        f"- **Required Fields**: `{contract['required_fields']}`",
        f"- **Additional Properties Allowed**: `{contract['additional_properties_allowed']}`",
        f"- **Required Output Files**: `{contract['required_files']}`",
    ]
    if contract.get("field_specs"):
        lines.append("- **Declared Field Types**:")
        for k, sp in list(contract["field_specs"].items())[:20]:
            t = sp.get("type", "any")
            req_tag = "required" if k in contract["required_fields"] else "optional"
            extra = f", enum={sp['enum']}" if "enum" in sp else ""
            lines.append(f"  - `{k}`: `{t}` ({req_tag}{extra})")

    lines.extend(["", "## 2. Input Inventory & Evidence Index"])
    for d in docs:
        pages_note = f", pages={len(d['pages'])}" if d.get("pages") else ""
        lines.append(
            f"- `{d['rel_path']}` | parse=`{d['parse_status']}`{pages_note} | chars={len(d['text'])} | sha256=`{(d['sha256'] or '')[:12]}`"
            + (f" | err=`{d['error_code']}`" if d.get("error_code") else "")
        )
    lines.append(f"- Total indexed evidence cards: `{len(evidence_cards)}` (query on demand via `/skills/weekly-skill/scripts/stat_verify_cli.py evidence --work /app/work --search <term>` or `--id E0001`).")

    if exceptions:
        lines.append("\n### Unreadable / Corrupt / Scanned Exceptions (Must Keep `status: \"partial\"` or `\"blocked\"`)")
        for ex in exceptions[:15]:
            lines.append(f"- **{ex.get('error_code')}** (`{ex.get('path')}`): {ex.get('detail')}")

    lines.extend([
        "",
        "## 3. Provisional Automated Screening Summary (Confirm in Source Context; Full Ledger: `/app/output/statistical_verification_ledger.json`)",
        f"- **statcheck**: `{len(sc_ver)}` verified | `{len(sc_contra)}` candidate contradiction(s) | `{len(sc_ambig)}` ambiguous",
        f"- **CI checks**: `{len(ci_ver)}` verified | `{len(ci_contra)}` candidate contradiction(s) | `{len(ci_ambig)}` ambiguous",
        f"- **k/N pct**: `{len(pct_ver)}` verified | `{len(pct_contra)}` candidate contradiction(s)",
        f"- **Additive table totals**: `{len(tbl_ver)}` verified | `{len(tbl_contra)}` candidate contradiction(s)",
    ])

    if sc_contra or sc_ambig or ci_contra or ci_ambig or pct_contra or tbl_contra:
        lines.append("\n### Flagged Candidates Requiring Manuscript Context Confirmation")
        for x in sc_contra[:15]:
            if x.get("p_recomputed_two_tailed") is not None:
                detail_str = f"two-tailed `p={x['p_recomputed_two_tailed']}` (envelope `{x.get('p_rounding_envelope')}`)"
            else:
                detail_str = str(x.get("detail") or x.get("verdict"))
            lines.append(
                f"- **[STATCHECK:{x['verdict']}/{x['severity']}]** `{x['source_file']}@{x['locator']}` ({x['section']}): "
                f"`{x['verbatim_quote']}` -> {detail_str}"
            )
        for x in sc_ambig[:10]:
            lines.append(
                f"- **[STATCHECK:ambiguous]** `{x['source_file']}@{x['locator']}`: `{x['verbatim_quote']}` -> "
                f"2-tailed=`{x.get('p_recomputed_two_tailed')}`, 1-tailed=`{x.get('p_recomputed_one_tailed')}`"
            )
        for x in ci_contra[:10]:
            codes = [i["code"] for i in x["issues"] if i["classification"] == "contradiction"]
            lines.append(f"- **[CI:{codes}]** `{x['source_file']}@{x['locator']}`: `{x['verbatim_quote']}`")
        for x in ci_ambig[:8]:
            codes = [i["code"] for i in x["issues"] if i["classification"] == "ambiguous"]
            lines.append(f"- **[CI:ambiguous:{codes}]** `{x['source_file']}@{x['locator']}`: `{x['verbatim_quote']}`")
        for x in pct_contra[:10]:
            lines.append(f"- **[PCT:{x['code']}]** `{x['source_file']}@{x['locator']}`: `{x['verbatim_quote']}` -> {x.get('detail')}")
        for x in tbl_contra[:10]:
            lines.append(f"- **[TABLE_SUM]** `{x['source_file']}@{x['locator']}` col `{x['column']}`: sum=`{x['recomputed_sum']}` vs declared=`{x['declared_total']}`")
    else:
        lines.append("\n- No automated contradictions flagged (clean manuscripts should NOT be forced into defect verdicts; still inspect full text across all 5 facets and 6 review dimensions).")

    if n_mentions:
        lines.append("\n## 4. Sample-Size (`N`/`n`) Flow Across Sections")
        seen_n = set()
        shown = 0
        for nm in n_mentions:
            key = (nm["section"], nm["symbol"], nm["value"])
            if key in seen_n:
                continue
            seen_n.add(key)
            lines.append(f"- `{nm['source_file']}@{nm['locator']}` ({nm['section']}): `{nm['symbol']}={nm['value']}` — `{nm['verbatim_quote'][:120]}`")
            shown += 1
            if shown >= 12:
                break

    lines.append("\n## 5. Informational Keyword Cues (Verify in Full Text; Absence Here != Unreported)")
    for facet, flags in cues.items():
        not_seen = [k.replace("_seen", "") for k, v in flags.items() if not v]
        seen_list = [k.replace("_seen", "") for k, v in flags.items() if v]
        lines.append(f"- `{facet}`: seen=`{seen_list}` | not_seen_in_scan=`{not_seen}`")

    return "\n".join(lines) + "\n"


def _existing_result_is_authored(res_path: pathlib.Path, work_dir: pathlib.Path) -> bool:
    if not res_path.is_file() or res_path.stat().st_size == 0:
        return False
    prev_state_p = work_dir / "inspect_state.json"
    if prev_state_p.is_file():
        try:
            prev_st = json.loads(prev_state_p.read_text(encoding="utf-8"))
            prev_ckpt_sha = prev_st.get("early_checkpoint_sha256")
            if prev_ckpt_sha:
                from review_common import sha256_file
                # If the agent modified result.json AT ALL (even a draft still containing TODO!), preserve it!
                return sha256_file(res_path) != prev_ckpt_sha
        except Exception:
            pass
    try:
        obj = json.loads(res_path.read_text(encoding="utf-8"))
        return len(scan_placeholders(obj)) == 0
    except Exception:
        return True


def run_inspect(
    input_dir: pathlib.Path,
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    *,
    force_reset: bool = False,
) -> Dict[str, Any]:
    from review_common import sha256_file
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "audit_log.jsonl"
    res_path = output_dir / "result.json"

    preserved_existing = (not force_reset) and _existing_result_is_authored(res_path, work_dir)
    if force_reset and log_path.exists():
        log_path.unlink()

    tools = detect_available_tools()
    append_jsonl(log_path, {
        "ts": utc_now_iso(), "event": "step1_inspect_start",
        "input_dir": str(input_dir), "tools": tools,
        "preserved_existing_result": preserved_existing,
    })

    contract = parse_native_contract(input_dir)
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
        if doc["parse_status"] in ("ok", "partial_scanned_pages") and rel not in ("case.json", "task.md"):
            secs = segment_manuscript_sections(doc["text"])
            manuscript_texts.append(doc["text"])
            all_statchecks.extend(_scan_statcheck(rel, doc["text"], secs))
            all_ci.extend(_scan_ci_checks(rel, doc["text"], secs))
            all_pct.extend(_scan_percentage_checks(rel, doc["text"], secs))
            all_tables.extend(_scan_table_totals(rel, doc["text"], doc["tables"]))
            all_n.extend(_scan_sample_size_mentions(rel, doc["text"], secs))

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
    cues = _scan_reporting_cues(combined_text)
    evidence_cards = build_evidence_index(docs)

    # Include mixed scanned PDF pages AND zero-byte non-control materials in unreadable_count!
    unreadable_docs = [
        d for d in docs
        if d["parse_status"] in ("unreadable", "error", "scanned_or_no_text", "partial_scanned_pages")
        or (d["parse_status"] == "empty" and d["rel_path"] not in ("case.json", "task.md"))
    ]

    input_manifest = [
        {
            "source_file": d["rel_path"],
            "sha256": d["sha256"],
            "size_bytes": d["sniff"].get("size_bytes", 0),
            "parse_status": d["parse_status"],
            "empty_pages": d.get("empty_pages") or [],
            "method": d["method"],
            "error_code": d["error_code"],
        }
        for d in docs
    ]

    ev_path = work_dir / "evidence_index.jsonl"
    with ev_path.open("w", encoding="utf-8") as f:
        for card in evidence_cards:
            f.write(json.dumps(card, ensure_ascii=False) + "\n")

    ledger = {
        "case_id": contract["case_id"],
        "generated_at": utc_now_iso(),
        "scope_and_boundary_notice": SCOPE_AND_BOUNDARY_NOTICE,
        "summary_counts": {
            "statcheck_total": len(all_statchecks),
            "statcheck_verified": sum(1 for x in all_statchecks if x["classification"] == "verified"),
            "statcheck_contradictions": sum(1 for x in all_statchecks if x["classification"] == "contradiction"),
            "statcheck_ambiguous": sum(1 for x in all_statchecks if x["classification"] == "ambiguous"),
            "ci_total": len(all_ci),
            "ci_contradictions": sum(1 for x in all_ci if x["classification"] == "contradiction"),
            "pct_total": len(all_pct),
            "pct_contradictions": sum(1 for x in all_pct if x["classification"] == "contradiction"),
            "table_total_checks": len(all_tables),
            "table_total_contradictions": sum(1 for x in all_tables if x["classification"] == "contradiction"),
        },
        "statcheck_checks": all_statchecks,
        "ci_checks": all_ci,
        "percentage_checks": all_pct,
        "table_total_checks": all_tables,
        "sample_size_mentions": all_n,
    }
    ledger_path = output_dir / "statistical_verification_ledger.json"
    if not (preserved_existing and ledger_path.is_file()):
        write_json(ledger_path, ledger)

    early_checkpoint_sha: Optional[str] = None
    prev_state_p = work_dir / "inspect_state.json"
    if preserved_existing and prev_state_p.is_file():
        try:
            early_checkpoint_sha = json.loads(prev_state_p.read_text(encoding="utf-8")).get("early_checkpoint_sha256")
        except Exception:
            early_checkpoint_sha = None
    if not preserved_existing:
        early_note = (
            f"Early honest checkpoint after Step 1 deterministic scan ({len(docs)} input file(s), "
            f"{len(unreadable_docs)} unreadable/incomplete, {len(all_statchecks)} statcheck(s), {len(all_ci)} CI(s), "
            f"{len(all_pct)} percentage(s)). Full methodological review is in progress."
        )
        early_result = build_early_partial_checkpoint(
            contract,
            sources_manifest=input_manifest,
            exceptions=file_excs,
            note=early_note,
        )
        write_json(res_path, early_result)
        early_checkpoint_sha = sha256_file(res_path)

    inspect_state = {
        "version": "3.1",
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools": tools,
        "contract": {k: v for k, v in contract.items() if k != "task_md_text"},
        "input_manifest": input_manifest,
        "unreadable_count": len(unreadable_docs),
        "file_exceptions": file_excs,
        "evidence_count": len(evidence_cards),
        "ledger_summary": ledger["summary_counts"],
        "early_checkpoint_sha256": early_checkpoint_sha,
        "preserved_existing_result": preserved_existing,
    }
    write_json(work_dir / "inspect_state.json", inspect_state)

    brief_md = _render_compact_brief(
        contract, docs, evidence_cards, all_statchecks, all_ci, all_pct, all_tables, all_n, cues, file_excs
    )
    (work_dir / "review_brief.md").write_text(brief_md, encoding="utf-8")

    append_jsonl(log_path, {
        "ts": utc_now_iso(),
        "event": "step1_inspect_complete",
        "case_id": contract["case_id"],
        "files": len(docs),
        "evidence_cards": len(evidence_cards),
        "preserved_existing_result": preserved_existing,
        "ledger_summary": ledger["summary_counts"],
    })
    return inspect_state


def main() -> int:
    ap = argparse.ArgumentParser(description="Step 1 read-only manuscript inspector, evidence indexer & statistical screener (v3.1).")
    ap.add_argument("--input", required=True, help="Path to /input directory (read-only)")
    ap.add_argument("--work", required=True, help="Path to /app/work directory")
    ap.add_argument("--output", required=True, help="Path to /app/output directory")
    ap.add_argument("--force-reset", action="store_true", help="Explicitly overwrite existing authored result.json and reset audit log")
    args = ap.parse_args()

    state = run_inspect(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output), force_reset=args.force_reset)
    print(json.dumps({
        "case_id": state["contract"]["case_id"],
        "required_fields": state["contract"]["required_fields"],
        "additional_properties_allowed": state["contract"]["additional_properties_allowed"],
        "required_files": state["contract"]["required_files"],
        "files_inventoried": len(state["input_manifest"]),
        "unreadable_count": state["unreadable_count"],
        "evidence_cards": state["evidence_count"],
        "preserved_existing_result": state["preserved_existing_result"],
        "ledger_summary": state["ledger_summary"],
        "brief_path": str(pathlib.Path(args.work) / "review_brief.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
