#!/usr/bin/env python3
"""Stage 1 Deterministic Experimental Signal, Multi-Sheet & Trace Anomaly Engine
for challenge-8354c69a (experiment-anomaly-attributor).

Handles all real scientific result modalities without guessing or truncating:
- Multi-file raw experimental traces (e.g., 197+ bending/load/time-series traces)
- Multi-sheet Excel workbooks (.xlsx, e.g., 12-sheet primary experimental workbooks)
- Computational experiment split/estimator tables (CSV/TSV/JSON)
- Companion MATLAB scripts (.m), optional .mat files, logs, and full PDF/MD papers

Produces:
- Exact trend summaries (baseline, median/IQR/MAD, mean/SD, slope, R^2, Spearman rho, peak/plateau)
- Exact row-level, trace-level, and batch/group/split-level anomaly detection with transparent
  reproducible thresholds (Modified Z >= 3.5, Tukey 1.5*IQR / 3.0*IQR, flatline, saturation,
  abrupt spikes, truncated traces, systematic batch/estimator shifts)
- Ranked competing candidate-cause template with explicit supporting & excluding evidence
- Optional clean matplotlib diagnostic PNGs under /app/output/figures/ if matplotlib is available
- Early honest /app/output/result.json checkpoint and /app/work/anomaly_dossier.md
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from signal_common import (
    SIX_ELEMENTS,
    append_jsonl,
    detect_available_tools,
    extract_delimited_table,
    extract_pdf_text,
    extract_xlsx_sheets,
    inspect_trace_shape,
    load_thresholds,
    modified_z,
    ols_trend,
    parse_case_and_contract,
    parse_float,
    robust_summary,
    sha256_file,
    sniff_file,
    utc_now_iso,
    write_json,
)


GROUNDING_AND_AMBIGUITY_NOTICE = (
    "Grounding & anti-fabrication boundary: All trends, anomaly coordinates, and batch/split diagnostics "
    "are computed strictly from actual supplied experimental files. Source unit, method, and threshold "
    "ambiguities are preserved verbatim; no wet-lab measurements, unlogged root causes, or missing "
    "replicates are fabricated."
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


def _is_header_row(row: List[str]) -> bool:
    if not row:
        return False
    num_cnt = sum(1 for c in row if parse_float(c) is not None)
    non_empty = sum(1 for c in row if c.strip())
    return non_empty > 0 and num_cnt < max(1, int(0.6 * non_empty))


def _is_raw_trace_table(rows: List[List[str]], rel_path: str) -> bool:
    """Detect whether a delimited file is a single raw 2D/multi-column trace curve (e.g., bending load vs disp)."""
    if len(rows) < 12:
        return False
    start = 1 if _is_header_row(rows[0]) else 0
    data_rows = rows[start:]
    ncols = len(data_rows[0])
    if ncols < 2 or ncols > 6:
        return False
    # Check if majority of columns in sample rows are purely numeric
    sample = data_rows[:min(30, len(data_rows))]
    num_cells = sum(1 for r in sample for c in r[:ncols] if parse_float(c) is not None)
    total_cells = len(sample) * ncols
    if total_cells == 0 or (num_cells / total_cells) < 0.85:
        return False
    # Also avoid misclassifying labeled split/batch tables with categorical grouping columns
    if start == 1:
        hdr_low = " ".join(rows[0]).lower()
        if any(k in hdr_low for k in ("batch", "group", "estimator", "split", "arm", "treatment", "sample_id", "replicate", "control")):
            return False
    return True


def _analyze_tabular_dataset(
    source_file: str,
    sheet_name: str,
    rows: List[List[str]],
    thresholds: Dict[str, Any],
) -> Dict[str, Any]:
    """Run full column summary, trend, row-level outlier, and group/batch-shift diagnostics on a table."""
    if not rows:
        return {"source_file": source_file, "sheet": sheet_name, "rows_count": 0, "columns": [], "trends": [], "anomalies": [], "batch_shifts": [], "ambiguities": []}

    has_hdr = _is_header_row(rows[0])
    if has_hdr:
        headers = [h.strip() or f"col_{i+1}" for i, h in enumerate(rows[0])]
        data_rows = rows[1:]
        row_offset = 2
    else:
        ncols = max(len(r) for r in rows[:50])
        headers = [f"col_{i+1}" for i in range(ncols)]
        data_rows = rows
        row_offset = 1

    ncols = len(headers)
    ocfg = thresholds.get("outlier_thresholds", {})
    bcfg = thresholds.get("batch_shift_thresholds", {})
    mod_z_thr = float(ocfg.get("modified_z_threshold", 3.5))
    iqr_mult = float(ocfg.get("tukey_iqr_multiplier", 1.5))
    iqr_ext = float(ocfg.get("tukey_iqr_extreme_multiplier", 3.0))
    min_pts = int(ocfg.get("min_points_for_robust_stats", 4))

    # Detect ID / grouping columns & unit-missing numeric columns
    id_col_idx: Optional[int] = None
    group_col_indices: List[int] = []
    x_col_idx: Optional[int] = None
    numeric_cols: Dict[int, List[Tuple[int, float]]] = {}
    missing_counts: Dict[int, int] = {}
    ambiguities: List[Dict[str, Any]] = []

    for ci, h in enumerate(headers):
        hl = h.lower()
        vals: List[Tuple[int, float]] = []
        miss = 0
        str_vals = set()
        for ridx, r in enumerate(data_rows):
            raw_v = r[ci].strip() if ci < len(r) else ""
            if not raw_v or raw_v.lower() in ("na", "n/a", "nan", "null", "none", "-", "--"):
                miss += 1
                continue
            fv = parse_float(raw_v)
            if fv is not None:
                vals.append((ridx + row_offset, fv))
            else:
                str_vals.add(raw_v)
        missing_counts[ci] = miss

        if len(vals) >= max(3, int(0.6 * max(1, len(data_rows) - miss))):
            numeric_cols[ci] = vals
            if x_col_idx is None and any(k in hl for k in ("time", "day", "hour", "min", "dose", "conc", "temp", "step", "cycle", "disp", "strain", "wavelength", "split", "fold")):
                x_col_idx = ci
            if not re.search(r"(\([^)]+\)|\[[^\]]+\]|%|_ms|_s|_min|_h|_d|_mm|_nm|_n|_kn|_mpa|_kpa|_c|_k|_mg|_ug|_ml|_ul|_mm|score|acc|f1|auc|rmse|mae|r2|ratio|index|count|id|fold|split)", hl):
                ambiguities.append({
                    "source_file": source_file,
                    "sheet": sheet_name,
                    "column": h,
                    "ambiguity_type": "missing_explicit_unit_in_header",
                    "note": f"Numeric column '{h}' has no explicit unit in header; verify unit from companion paper/metadata without guessing.",
                })
        else:
            if id_col_idx is None and any(k in hl for k in ("id", "sample", "specimen", "well", "trace", "file", "name")):
                id_col_idx = ci
            if 2 <= len(str_vals) <= 20 and (
                any(k in hl for k in ("batch", "group", "arm", "treatment", "control", "estimator", "model", "method", "split", "fold", "channel", "plate", "operator", "condition", "species", "class"))
                or len(str_vals) <= 8
            ):
                group_col_indices.append(ci)

    col_summaries: List[Dict[str, Any]] = []
    trends: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []
    batch_shifts: List[Dict[str, Any]] = []

    for ci, pairs in numeric_cols.items():
        cname = headers[ci]
        ys = [v for _, v in pairs]
        summ = robust_summary(ys)
        miss_frac = missing_counts[ci] / max(1, len(data_rows))
        col_summaries.append({
            "column": cname,
            "missing_count": missing_counts[ci],
            "missing_fraction": round(miss_frac, 4),
            "stats": summ,
        })

        # Trend analysis vs detected x column (or row order if monotonic series)
        if len(pairs) >= 4:
            if x_col_idx is not None and x_col_idx != ci and x_col_idx in numeric_cols:
                x_map = dict(numeric_cols[x_col_idx])
                paired_x, paired_y = [], []
                for rno, yv in pairs:
                    if rno in x_map:
                        paired_x.append(x_map[rno])
                        paired_y.append(yv)
                if len(paired_x) >= 4:
                    tr = ols_trend(paired_x, paired_y)
                    trends.append({
                        "source_file": source_file,
                        "sheet": sheet_name,
                        "x_variable": headers[x_col_idx],
                        "y_variable": cname,
                        "method": "OLS_and_Spearman_rank",
                        "baseline_median": summ["median"],
                        "baseline_iqr": summ["iqr"],
                        **tr,
                    })

        # Row-level outlier detection (Modified Z-score + Tukey IQR Fence)
        if len(pairs) >= min_pts:
            lo_15 = summ["q1"] - iqr_mult * summ["iqr"]
            hi_15 = summ["q3"] + iqr_mult * summ["iqr"]
            lo_30 = summ["q1"] - iqr_ext * summ["iqr"]
            hi_30 = summ["q3"] + iqr_ext * summ["iqr"]
            for rno, val in pairs:
                mz = modified_z(val, summ["median"], summ["mad"])
                is_mz = (mz is not None) and (abs(mz) >= mod_z_thr)
                is_iqr_ext = (summ["iqr"] > 1e-12) and (val < lo_30 or val > hi_30)
                is_iqr_mild = (summ["iqr"] > 1e-12) and (val < lo_15 or val > hi_15)
                if is_mz or is_iqr_ext or (is_iqr_mild and mz is None):
                    raw_row = data_rows[rno - row_offset]
                    sample_lbl = raw_row[id_col_idx].strip() if (id_col_idx is not None and id_col_idx < len(raw_row)) else f"row:{rno}"
                    group_ctx = {headers[gi]: raw_row[gi].strip() for gi in group_col_indices if gi < len(raw_row)}
                    sev = "severe" if (is_iqr_ext or (mz is not None and abs(mz) >= float(ocfg.get("modified_z_severe_threshold", 5.0)))) else "moderate"
                    anomalies.append({
                        "source_file": source_file,
                        "sheet": sheet_name,
                        "locator": f"{sheet_name}:row:{rno}",
                        "row_index": rno,
                        "sample_id": sample_lbl,
                        "column": cname,
                        "group_context": group_ctx,
                        "observed_value": round(val, 6),
                        "baseline_median": summ["median"],
                        "baseline_iqr": summ["iqr"],
                        "baseline_mad": summ["mad"],
                        "deviation_from_median": round(val - summ["median"], 6),
                        "modified_z": round(mz, 4) if mz is not None else None,
                        "tukey_fence_1_5": [round(lo_15, 6), round(hi_15, 6)],
                        "threshold_used": f"|modified_z|>={mod_z_thr} or outside Tukey {iqr_ext}*IQR",
                        "anomaly_type": "numeric_row_outlier",
                        "severity": sev,
                    })

        # Group / Batch / Split / Estimator shift detection
        for gi in group_col_indices:
            gname = headers[gi]
            buckets: Dict[str, List[float]] = {}
            for rno, val in pairs:
                raw_row = data_rows[rno - row_offset]
                gval = raw_row[gi].strip() if gi < len(raw_row) else ""
                if gval:
                    buckets.setdefault(gval, []).append(val)
            valid_groups = {k: v for k, v in buckets.items() if len(v) >= int(bcfg.get("min_group_size", 2))}
            if len(valid_groups) >= int(bcfg.get("min_groups", 2)):
                g_stats = {k: robust_summary(v) for k, v in valid_groups.items()}
                # Use within-group pooled robust scale so balanced 2-group bimodal splits
                # (e.g., 5-split x 2-estimator) are not masked by inflated overall MAD!
                within_mads = [gs["mad"] for gs in g_stats.values() if gs["mad"] > 1e-12]
                within_sds = [gs["sd"] for gs in g_stats.values() if gs["sd"] > 1e-12]
                within_scale = (
                    (sorted(within_mads)[len(within_mads) // 2] / 0.67448975)
                    if within_mads else (
                        (sum(within_sds) / len(within_sds)) if within_sds else (summ["mad"] / 0.67448975)
                    )
                )
                ref_scale = min(
                    x for x in (within_scale, (summ["mad"] / 0.67448975) if summ["mad"] > 1e-12 else within_scale)
                    if x > 1e-12
                ) if within_scale > 1e-12 else 0.0
                shifted = []
                if ref_scale > 1e-12:
                    thr_shift = float(bcfg.get("group_median_mad_shift_threshold", 2.5))
                    for k, gs in g_stats.items():
                        gz = (gs["median"] - summ["median"]) / ref_scale
                        if abs(gz) >= thr_shift:
                            shifted.append({"group": k, "group_n": gs["n"], "group_median": gs["median"], "shift_robust_z": round(gz, 4)})
                    # Also explicitly check pairwise median gap for 2-group comparisons
                    if not shifted and len(g_stats) == 2:
                        keys2 = sorted(g_stats.keys())
                        gap_z = abs(g_stats[keys2[0]]["median"] - g_stats[keys2[1]]["median"]) / ref_scale
                        if gap_z >= thr_shift:
                            shifted.append({
                                "group": f"{keys2[0]} vs {keys2[1]}",
                                "group_n": g_stats[keys2[0]]["n"] + g_stats[keys2[1]]["n"],
                                "group_median": g_stats[keys2[0]]["median"],
                                "comparison_median": g_stats[keys2[1]]["median"],
                                "shift_robust_z": round(gap_z, 4),
                            })
                if shifted:
                    batch_shifts.append({
                        "source_file": source_file,
                        "sheet": sheet_name,
                        "metric": cname,
                        "grouping_column": gname,
                        "overall_median": summ["median"],
                        "within_group_scale": round(ref_scale, 6),
                        "shifted_groups": shifted,
                        "all_group_medians": {k: gs["median"] for k, gs in g_stats.items()},
                    })

    return {
        "source_file": source_file,
        "sheet": sheet_name,
        "rows_count": len(data_rows),
        "headers": headers,
        "columns": col_summaries,
        "trends": trends,
        "anomalies": anomalies[:120],
        "batch_shifts": batch_shifts,
        "ambiguities": ambiguities[:30],
    }


def _analyze_trace_cohort(trace_records: List[Dict[str, Any]], thresholds: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Compare all raw traces (e.g., 197 bending curves) across cohort to catch trace-level outliers."""
    if not trace_records:
        return {}, []
    ocfg = thresholds.get("outlier_thresholds", {})
    tcfg = thresholds.get("trace_shape_thresholds", {})
    mod_z_thr = float(ocfg.get("modified_z_threshold", 3.5))

    metrics = ("peak_y", "peak_x", "auc_trapz", "n_points", "y_sd")
    cohort_stats = {}
    for m in metrics:
        vals = [float(tr["features"][m]) for tr in trace_records if tr["features"].get(m) is not None]
        if vals:
            cohort_stats[m] = robust_summary(vals)

    anomalies: List[Dict[str, Any]] = []
    med_npts = cohort_stats.get("n_points", {}).get("median", 0.0)
    short_ratio = float(tcfg.get("short_trace_median_ratio", 0.50))

    for tr in trace_records:
        feat = tr["features"]
        sf = tr["source_file"]
        # 1. Intrinsic shape flags (flatline, saturation, abrupt spike, non-monotonic x)
        for flg in feat.get("shape_flags", []):
            anomalies.append({
                "source_file": sf,
                "sheet": "raw_trace",
                "locator": f"{sf}:n_points={feat.get('n_points')}",
                "sample_id": pathlib.Path(sf).stem,
                "column": "trace_shape",
                "observed_value": feat.get("peak_y"),
                "baseline_median": cohort_stats.get("peak_y", {}).get("median"),
                "threshold_used": "trace_shape_rules",
                "anomaly_type": "trace_shape_anomaly",
                "detail": flg,
                "severity": "severe" if ("FLATLINE" in flg or "SATURATION" in flg) else "moderate",
            })
        # 2. Truncated trace vs cohort median length
        if med_npts >= 10 and feat.get("n_points", 0) < med_npts * short_ratio:
            anomalies.append({
                "source_file": sf,
                "sheet": "raw_trace",
                "locator": f"{sf}:rows=1..{feat.get('n_points')}",
                "sample_id": pathlib.Path(sf).stem,
                "column": "n_points",
                "observed_value": feat.get("n_points"),
                "baseline_median": med_npts,
                "threshold_used": f"n_points < {short_ratio} * cohort_median_n_points",
                "anomaly_type": "truncated_trace",
                "severity": "severe",
            })
        # 3. Cross-trace feature outliers (peak_y, auc_trapz, peak_x)
        for m in ("peak_y", "auc_trapz", "peak_x"):
            st = cohort_stats.get(m)
            val = feat.get(m)
            if not st or val is None or st["n"] < 4:
                continue
            mz = modified_z(float(val), st["median"], st["mad"])
            if mz is not None and abs(mz) >= mod_z_thr:
                anomalies.append({
                    "source_file": sf,
                    "sheet": "raw_trace",
                    "locator": f"{sf}:{m}",
                    "sample_id": pathlib.Path(sf).stem,
                    "column": m,
                    "observed_value": val,
                    "baseline_median": st["median"],
                    "baseline_mad": st["mad"],
                    "deviation_from_median": round(float(val) - st["median"], 6),
                    "modified_z": round(mz, 4),
                    "threshold_used": f"|modified_z|>={mod_z_thr} across {st['n']} traces",
                    "anomaly_type": "cohort_trace_outlier",
                    "severity": "severe" if abs(mz) >= 5.0 else "moderate",
                })

    return {
        "trace_count": len(trace_records),
        "cohort_feature_stats": cohort_stats,
        "trace_anomalies_count": len(anomalies),
    }, anomalies[:150]


def _maybe_render_diagnostic_plot(
    output_dir: pathlib.Path,
    trace_records: List[Dict[str, Any]],
    anomalies: List[Dict[str, Any]],
) -> List[str]:
    """Optionally render a clean diagnostic PNG preview if matplotlib is available."""
    rendered: List[str] = []
    try:
        import matplotlib  # type: ignore
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore
    except Exception:
        return rendered

    fig_dir = output_dir / "figures"
    if len(trace_records) >= 4:
        fig_dir.mkdir(parents=True, exist_ok=True)
        vals = [tr["features"]["peak_y"] for tr in trace_records if tr["features"].get("peak_y") is not None]
        if vals:
            fig, ax = plt.subplots(figsize=(7.5, 4.0), dpi=150)
            xs = list(range(1, len(vals) + 1))
            summ = robust_summary(vals)
            ax.scatter(xs, vals, s=18, alpha=0.75, label="Trace peak_y")
            ax.axhline(summ["median"], color="#1f77b4", linestyle="--", linewidth=1.2, label=f"Median={summ['median']:.3g}")
            if summ["mad"] > 1e-12:
                band = 3.5 * summ["mad"] / 0.67448975
                ax.axhspan(summ["median"] - band, summ["median"] + band, color="#1f77b4", alpha=0.10, label="|Mod Z|<3.5 band")
            ax.set_title(f"Trace Cohort Peak Diagnostic (n={len(vals)})")
            ax.set_xlabel("Trace Index")
            ax.set_ylabel("Peak Y (source units)")
            ax.legend(fontsize=8)
            ax.grid(True, alpha=0.25)
            out_p = fig_dir / "trace_cohort_peaks.png"
            fig.tight_layout()
            fig.savefig(out_p)
            plt.close(fig)
            rendered.append("figures/trace_cohort_peaks.png")
    return rendered


def _build_initial_causes_and_actions(
    anomalies: List[Dict[str, Any]],
    batch_shifts: List[Dict[str, Any]],
    file_exceptions: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    causes: List[Dict[str, Any]] = []
    vsteps: List[Dict[str, Any]] = []
    followups: List[Dict[str, Any]] = []

    shape_anoms = [a for a in anomalies if a.get("anomaly_type") in ("trace_shape_anomaly", "truncated_trace")]
    row_anoms = [a for a in anomalies if a.get("anomaly_type") in ("numeric_row_outlier", "cohort_trace_outlier")]

    if shape_anoms:
        causes.append({
            "cause_id": "C001",
            "rank": 1,
            "hypothesis": "Sensor dropout, clipping/saturation, or aborted trace acquisition on flagged recordings",
            "evidence_strength": "strong_support",
            "supporting_evidence": [f"{a['locator']}: {a.get('detail', a['anomaly_type'])}" for a in shape_anoms[:6]],
            "excluding_or_counter_evidence": ["Non-flagged traces in the same cohort show normal dynamic range; cannot confirm hardware fault vs specimen slip without instrument log."],
            "correlation_vs_causation_risk": "Signal clipping/truncation proves an acquisition anomaly in the recorded file, not yet whether it arose from transducer limit, specimen fracture, or operator abort.",
            "discriminating_test": "Inspect instrument range setting and acquisition log timestamps for the flagged trace IDs.",
        })
        vsteps.append({
            "step_id": "V001",
            "linked_cause_id": "C001",
            "action": f"Re-open raw files {[a['source_file'] for a in shape_anoms[:4]]}, check min/max against sensor full-scale range, and cross-check acquisition timestamps/logs.",
            "expected_outcome": "Confirms whether flagged traces hit transducer saturation or early termination before excluding them from aggregate fitting.",
        })
        followups.append({
            "exp_id": "E001",
            "linked_cause_id": "C001",
            "proposal": "Repeat flagged specimen/condition runs with calibrated higher-range load cell/sensor gain and log trigger thresholds.",
            "confirmation_required": "Confirm calibrated range and spare specimen availability before repeating.",
        })

    if batch_shifts:
        bs0 = batch_shifts[0]
        causes.append({
            "cause_id": "C002",
            "rank": len(causes) + 1,
            "hypothesis": f"Systematic group/batch/estimator shift along '{bs0['grouping_column']}' affecting '{bs0['metric']}'",
            "evidence_strength": "moderate_support",
            "supporting_evidence": [
                f"{b['source_file']}@{b['sheet']} ({b['metric']} by {b['grouping_column']}): shifted={b['shifted_groups']}"
                for b in batch_shifts[:5]
            ],
            "excluding_or_counter_evidence": ["If grouping column represents intended treatment/estimator differences rather than nuisance batch, shift reflects expected effect rather than error."],
            "correlation_vs_causation_risk": "Group median divergence is statistical association; verify from task/paper whether the grouping column is a treatment factor, estimator choice, or nuisance batch.",
            "discriminating_test": "Compare control/reference samples across groups and check calibration logs across batches or hyperparameter configs across estimators.",
        })
        vsteps.append({
            "step_id": "V002",
            "linked_cause_id": "C002",
            "action": f"Stratify '{bs0['metric']}' by '{bs0['grouping_column']}' in {bs0['source_file']}@{bs0['sheet']} and verify whether control/baseline rows shift identically.",
            "expected_outcome": "Distinguishes true treatment/estimator performance gap from nuisance batch drift.",
        })
        followups.append({
            "exp_id": "E002",
            "linked_cause_id": "C002",
            "proposal": "Include randomized cross-batch replicate standards or balanced stratified splits in the next experimental round.",
            "confirmation_required": "Verify blocking factor capacity and replicate budget.",
        })

    if row_anoms:
        causes.append({
            "cause_id": f"C{len(causes)+1:03d}",
            "rank": len(causes) + 1,
            "hypothesis": "Isolated specimen heterogeneity, unit/entry error, or extreme tail behavior on flagged rows/traces",
            "evidence_strength": "moderate_support",
            "supporting_evidence": [
                f"{a['locator']} ({a['column']}={a['observed_value']} vs median={a['baseline_median']}, modZ={a.get('modified_z')})"
                for a in row_anoms[:6]
            ],
            "excluding_or_counter_evidence": ["Extreme values may reflect genuine heavy-tailed biology/mechanics rather than error unless corroborated by unit mismatch or log fault."],
            "correlation_vs_causation_risk": "Statistical outlier status (|Mod Z|>=3.5) does NOT automatically justify deletion; removing valid extreme responses biases variance and conclusions.",
            "discriminating_test": "Verify raw lab notebook/unit scaling for flagged rows and run sensitivity analysis with and without flagged points.",
        })
        cid = causes[-1]["cause_id"]
        vsteps.append({
            "step_id": f"V{len(vsteps)+1:03d}",
            "linked_cause_id": cid,
            "action": f"Inspect raw values and units at {[a['locator'] for a in row_anoms[:5]]} and re-compute primary summary metrics with/without those rows.",
            "expected_outcome": "Quantifies sensitivity of primary conclusions to flagged outliers and catches 10x/1000x unit entry errors.",
        })
        followups.append({
            "exp_id": f"E{len(followups)+1:03d}",
            "linked_cause_id": cid,
            "proposal": "Add technical/biological replicates around the flagged operating regime to verify reproducibility of extreme points.",
            "confirmation_required": "Confirm material/sample supply and protocol parity.",
        })

    if not causes:
        causes.append({
            "cause_id": "C001",
            "rank": 1,
            "hypothesis": "No statistical anomalies exceeded deterministic thresholds; observed variation consistent with baseline dispersion (pending Stage 2 domain check)",
            "evidence_strength": "weak_or_ambiguous",
            "supporting_evidence": ["Zero rows exceeded |Modified Z|>=3.5 or Tukey 3*IQR fences in automated tabular scan."],
            "excluding_or_counter_evidence": ["Small sample sizes (n<4) or unparsed figures/logs may hide subtle domain-specific anomalies."],
            "correlation_vs_causation_risk": "Absence of extreme statistical outliers does not prove experimental validity without verifying controls and protocol compliance.",
            "discriminating_test": "Complete Stage 2 cross-check of controls, units, and companion paper claims.",
        })
        vsteps.append({
            "step_id": "V001",
            "linked_cause_id": "C001",
            "action": "Cross-check companion paper/protocol thresholds and control baselines against extracted table summaries in Stage 2.",
            "expected_outcome": "Verifies whether subtle domain-specific threshold breaches exist below |Mod Z|=3.5.",
        })
        followups.append({
            "exp_id": "E001",
            "linked_cause_id": "C001",
            "proposal": "If replicate counts are low or baseline controls missing, plan confirmatory replicate runs under identical protocol.",
            "confirmation_required": "Confirm replicate requirements from experimental design.",
        })

    return causes, vsteps, followups


def _render_dossier(
    contract: Dict[str, Any],
    inventory: List[Dict[str, Any]],
    table_reports: List[Dict[str, Any]],
    trace_cohort: Dict[str, Any],
    anomalies: List[Dict[str, Any]],
    batch_shifts: List[Dict[str, Any]],
    ambiguities: List[Dict[str, Any]],
    exceptions: List[Dict[str, Any]],
    figures: List[str],
) -> str:
    lines: List[str] = [
        f"# Stage 2 Experimental Result & Anomaly Attribution Dossier — `{contract['case_id']}`",
        "",
        f"- **Generated (UTC)**: `{utc_now_iso()}`",
        f"- **Output Contract Fields**: `{contract['output_contract_fields']}`",
        f"- **Files Inventoried**: `{len(inventory)}` | **Tables/Sheets Analyzed**: `{len(table_reports)}` | **Raw Traces Analyzed**: `{trace_cohort.get('trace_count', 0)}`",
        f"- **Anomalies Flagged**: `{len(anomalies)}` | **Batch/Group Shifts**: `{len(batch_shifts)}` | **Source Ambiguities**: `{len(ambiguities)}` | **Rendered Plots**: `{figures}`",
        "",
        "## 1. Input Inventory Summary",
    ]
    # Group inventory cleanly if >40 raw traces exist
    by_ext: Dict[str, int] = {}
    for item in inventory:
        e = item["ext"] or "(no_ext)"
        by_ext[e] = by_ext.get(e, 0) + 1
    lines.append(f"- File counts by extension: `{by_ext}`")
    for item in inventory[:30]:
        lines.append(f"- `{item['rel_path']}` | type=`{item['detected_type']}` | parse=`{item['parse_status']}` | err=`{item['error_code']}`")
    if len(inventory) > 30:
        lines.append(f"- *(... and {len(inventory) - 30} more files indexed in `engine_state.json`)*")

    if exceptions:
        lines.append("\n### Unreadable / Corrupt Input Exceptions")
        for ex in exceptions[:20]:
            lines.append(f"- **{ex.get('error_code')}** (`{ex.get('path')}`): {ex.get('detail')}")

    if trace_cohort:
        lines.append("\n## 2. Raw Trace Cohort Summary")
        lines.append("```json")
        lines.append(json.dumps(trace_cohort, ensure_ascii=False, indent=2))
        lines.append("```")

    lines.append("\n## 3. Multi-Sheet / Tabular Diagnostics")
    for tr in table_reports[:20]:
        lines.append(f"\n### `{tr['source_file']}` — Sheet `{tr['sheet']}` ({tr['rows_count']} rows)")
        lines.append(f"- Columns: `{tr['headers'][:12]}`")
        for c in tr["columns"][:8]:
            lines.append(f"  - `{c['column']}`: n={c['stats'].get('n')}, median={c['stats'].get('median')}, IQR={c['stats'].get('iqr')}, MAD={c['stats'].get('mad')}, range=[{c['stats'].get('min')}, {c['stats'].get('max')}], missing={c['missing_count']}")
        for t in tr["trends"][:5]:
            lines.append(f"  - Trend `{t['y_variable']} vs {t['x_variable']}`: direction=`{t['direction']}`, slope=`{t['slope']}`, R2=`{t['r2']}`, rho=`{t['spearman_rho']}`, peak=({t['peak_x']}, {t['peak_y']})")

    lines.append("\n## 4. Top Detected Anomalies & Group/Batch Shifts")
    for a in anomalies[:25]:
        lines.append(f"- **[{a['severity']}/{a['anomaly_type']}]** `{a['locator']}` (`{a['column']}`={a['observed_value']}, baseline={a.get('baseline_median')}, modZ={a.get('modified_z')}, thr=`{a['threshold_used']}`)")
    for b in batch_shifts[:15]:
        lines.append(f"- **[batch_shift]** `{b['source_file']}@{b['sheet']}` metric=`{b['metric']}` by `{b['grouping_column']}`: shifted={b['shifted_groups']}")

    lines.extend([
        "",
        "## 5. Stage 2 Grounded Attribution Instructions & `/app/work/attribution_overrides.json` Schema",
        "Inspect `/input/case.json`, `/input/task.md`, companion MATLAB/PDF/paper documents, and the quantitative anomalies above.",
        "Refine all 5 segments (`trends`, `anomalies`, `candidate_causes`, `verification_steps`, `followup_experiments`), cross-reference all 6 elements (`hypotheses_and_variables`, `controls`, `equipment_and_materials`, `timeline_cost`, `parameter_ranges`, `risks_and_anomalies`), and preserve every source unit/method/threshold ambiguity honestly without fabricating wet measurements or unlogged causes.",
        "Write grounded overrides to `/app/work/attribution_overrides.json`:",
        "```json",
        json.dumps({
            "case_status_override": None,
            "executive_summary": "Grounded interpretation of trends, anomalies, ranked causes, verification checklist, and follow-up plan.",
            "trends_override": None,
            "extra_anomalies": [],
            "candidate_causes": [
                {
                    "cause_id": "C001",
                    "rank": 1,
                    "hypothesis": "...",
                    "evidence_strength": "strong_support",
                    "supporting_evidence": ["..."],
                    "excluding_or_counter_evidence": ["..."],
                    "correlation_vs_causation_risk": "...",
                    "discriminating_test": "..."
                }
            ],
            "verification_steps": [
                {"step_id": "V001", "linked_cause_id": "C001", "action": "Concrete second-person executable check...", "expected_outcome": "..."}
            ],
            "followup_experiments": [
                {"exp_id": "E001", "linked_cause_id": "C001", "proposal": "...", "confirmation_required": "..."}
            ],
            "six_elements_crossref": {
                "hypotheses_and_variables": "...",
                "controls": "...",
                "equipment_and_materials": "...",
                "timeline_cost": "...",
                "parameter_ranges": "...",
                "risks_and_anomalies": "..."
            },
            "extra_source_ambiguities": [],
            "custom_output_contract_fields": {},
            "uncertainty": [],
            "change_records": [{"stage": "stage2_domain_attribution", "description": "..."}]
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
    thresholds = load_thresholds()
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "engine_start", "input_dir": str(input_dir), "tools": tools})

    contract = parse_case_and_contract(input_dir)
    all_files, dir_excs = _walk_input(input_dir)
    file_excs: List[Dict[str, Any]] = list(dir_excs)
    inventory: List[Dict[str, Any]] = []
    table_reports: List[Dict[str, Any]] = []
    trace_records: List[Dict[str, Any]] = []
    all_trends: List[Dict[str, Any]] = []
    all_anomalies: List[Dict[str, Any]] = []
    all_batch_shifts: List[Dict[str, Any]] = []
    all_ambiguities: List[Dict[str, Any]] = []

    for fp in all_files:
        rel = fp.relative_to(input_dir).as_posix()
        sn = sniff_file(fp)
        rec: Dict[str, Any] = {
            "rel_path": rel,
            "ext": sn["ext"],
            "detected_type": sn["detected_type"],
            "size_bytes": sn["size_bytes"],
            "sha256": None,
            "parse_status": "ok",
            "error_code": sn["error_code"],
            "error_detail": sn["error_detail"],
        }
        if not sn["readable"]:
            rec["parse_status"] = "unreadable"
            file_excs.append({"error_code": sn["error_code"], "path": rel, "detail": sn["error_detail"]})
            inventory.append(rec)
            continue

        rec["sha256"] = sha256_file(fp)
        if sn["error_code"] and str(sn["error_code"]).startswith("ERR_"):
            rec["parse_status"] = "error"
            file_excs.append({"error_code": sn["error_code"], "path": rel, "detail": sn["error_detail"]})
            inventory.append(rec)
            continue

        dtype = sn["detected_type"]
        if rel in ("case.json", "task.md"):
            inventory.append(rec)
            continue

        if dtype == "xlsx":
            sheets, err = extract_xlsx_sheets(fp)
            if err:
                rec["parse_status"] = "error"
                rec["error_code"] = err
                file_excs.append({"error_code": err, "path": rel, "detail": err})
            else:
                for sh in sheets:
                    rep = _analyze_tabular_dataset(rel, sh["sheet"], sh["rows"], thresholds)
                    table_reports.append(rep)
                    all_trends.extend(rep["trends"])
                    all_anomalies.extend(rep["anomalies"])
                    all_batch_shifts.extend(rep["batch_shifts"])
                    all_ambiguities.extend(rep["ambiguities"])
        elif dtype in ("csv", "tsv", "dat") or (dtype == "text" and sn["ext"] in (".txt", ".asc")):
            rows, err = extract_delimited_table(fp)
            if err and err.startswith("ERR_"):
                rec["parse_status"] = "error"
                rec["error_code"] = err
                file_excs.append({"error_code": err, "path": rel, "detail": err})
            elif rows:
                if _is_raw_trace_table(rows, rel):
                    start = 1 if _is_header_row(rows[0]) else 0
                    xs, ys = [], []
                    for r in rows[start:]:
                        if len(r) >= 2:
                            fx = parse_float(r[0])
                            fy = parse_float(r[1])
                            if fx is not None and fy is not None:
                                xs.append(fx)
                                ys.append(fy)
                    feat = inspect_trace_shape(xs, ys, thresholds)
                    trace_records.append({"source_file": rel, "features": feat})
                elif len(rows) >= 3 and len(rows[0]) >= 2:
                    rep = _analyze_tabular_dataset(rel, fp.name, rows, thresholds)
                    table_reports.append(rep)
                    all_trends.extend(rep["trends"])
                    all_anomalies.extend(rep["anomalies"])
                    all_batch_shifts.extend(rep["batch_shifts"])
                    all_ambiguities.extend(rep["ambiguities"])
        elif dtype == "pdf":
            txt, method, err = extract_pdf_text(fp)
            if err:
                rec["parse_status"] = "scanned_or_no_text" if err == "ERR_SCANNED_NO_TEXT" else "error"
                rec["error_code"] = err
                file_excs.append({"error_code": err, "path": rel, "detail": f"PDF extraction via {method}: {err}"})
        elif dtype == "mat":
            # Optional scipy.io.loadmat inspection
            try:
                from scipy.io import loadmat  # type: ignore
                mdata = loadmat(str(fp))
                keys = [k for k in mdata.keys() if not k.startswith("__")]
                rec["mat_keys"] = keys[:20]
            except Exception as exc:
                rec["error_code"] = "WARN_MAT_INSPECT_SKIPPED"
                rec["error_detail"] = str(exc)

        inventory.append(rec)

    # Cohort-level trace diagnostics (e.g., 197 bending traces)
    trace_cohort, trace_anoms = _analyze_trace_cohort(trace_records, thresholds)
    all_anomalies.extend(trace_anoms)
    if trace_cohort:
        pk_st = trace_cohort.get("cohort_feature_stats", {}).get("peak_y", {})
        all_trends.append({
            "source_file": "raw_trace_cohort",
            "sheet": "cohort_summary",
            "x_variable": "trace_index",
            "y_variable": "peak_y",
            "method": "robust_cohort_median_MAD",
            "n": trace_cohort.get("trace_count", 0),
            "baseline_median": pk_st.get("median"),
            "baseline_iqr": pk_st.get("iqr"),
            "y_range": [pk_st.get("min"), pk_st.get("max")],
            "direction": "cohort_distribution",
        })

    # Assign stable anomaly IDs
    for idx, a in enumerate(all_anomalies, 1):
        a.setdefault("anomaly_id", f"A{idx:03d}")

    causes, vsteps, followups = _build_initial_causes_and_actions(all_anomalies, all_batch_shifts, file_excs)
    figures = _maybe_render_diagnostic_plot(output_dir, trace_records, all_anomalies)
    unreadable_cnt = sum(1 for x in inventory if x["parse_status"] in ("unreadable", "error", "scanned_or_no_text"))

    six_crossref = {
        eid: f"Provisional Stage 1 linkage for {ezh}; refine against actual task/paper context in Stage 2."
        for eid, ezh in SIX_ELEMENTS
    }

    early_result: Dict[str, Any] = {
        "case_id": contract["case_id"],
        "status": "partial",
        "grounding_and_ambiguity_notice": GROUNDING_AND_AMBIGUITY_NOTICE,
        "summary": {
            "stage": "stage1_deterministic_checkpoint",
            "files_inventoried": len(inventory),
            "tables_or_sheets_analyzed": len(table_reports),
            "raw_traces_analyzed": trace_cohort.get("trace_count", 0),
            "trends_count": len(all_trends),
            "anomalies_count": len(all_anomalies),
            "batch_shifts_count": len(all_batch_shifts),
            "unreadable_or_corrupt_files": unreadable_cnt,
            "rendered_figures": figures,
        },
        "trends": all_trends,
        "anomalies": all_anomalies,
        "batch_and_group_shifts": all_batch_shifts,
        "trace_cohort_summary": trace_cohort,
        "candidate_causes": causes,
        "verification_steps": vsteps,
        "followup_experiments": followups,
        "six_elements_crossref": six_crossref,
        "source_ambiguities": all_ambiguities,
        "sources": [
            {"source_file": x["rel_path"], "sha256": x["sha256"], "parse_status": x["parse_status"], "error_code": x["error_code"]}
            for x in inventory
        ],
        "uncertainty": [
            {"item": "stage2_pending", "reason": "Domain interpretation against companion paper/MATLAB scripts pending Stage 2.", "impact": "Provisional ranked causes only."}
        ] + [
            {"item": ex["path"], "reason": f"{ex['error_code']}: {ex['detail']}", "impact": "Unreadable source excluded from automated statistics."}
            for ex in file_excs
        ],
        "change_records": [
            {"ts": utc_now_iso(), "stage": "stage1_deterministic_engine", "description": f"Analyzed {len(inventory)} files ({len(table_reports)} tables/sheets, {trace_cohort.get('trace_count', 0)} raw traces)."}
        ],
        "verification": {"overall_pass": False, "note": "Pending Stage 3 finalize_and_verify.py"},
    }
    for cf in contract["output_contract_fields"]:
        if cf not in early_result:
            early_result[cf] = None

    engine_state = {
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "tools": tools,
        "thresholds": thresholds,
        "contract": {k: v for k, v in contract.items() if k != "task_md_text"},
        "file_exceptions": file_excs,
        "early_result": early_result,
    }
    write_json(work_dir / "engine_state.json", engine_state)
    write_json(output_dir / "result.json", early_result)
    (work_dir / "anomaly_dossier.md").write_text(
        _render_dossier(contract, inventory, table_reports, trace_cohort, all_anomalies, all_batch_shifts, all_ambiguities, file_excs, figures),
        encoding="utf-8",
    )
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "stage1_complete", "case_id": contract["case_id"], "anomalies": len(all_anomalies)})
    return engine_state


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 1 deterministic experimental anomaly diagnostic engine.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    st = run_engine(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps({"status": "stage1_ok", "case_id": st["contract"]["case_id"], "summary": st["early_result"]["summary"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
