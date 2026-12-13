#!/usr/bin/env python3
"""Stage 1 Deterministic Experimental Signal, Multi-Sheet, Preamble-Trace & Paired-Split Engine
for challenge-8354c69a (experiment-anomaly-attributor v2.0).

Upgrades over v1.0:
- Adaptive multi-line instrument preamble & unit sub-header parser for raw trace cohorts (197+ curves)
- Adaptive multi-header row detection + unit merging across multi-sheet .xlsx/.xls workbooks (12+ sheets)
- Paired split x estimator comparison (per-split diff, win/loss/tie, paired t & exact p, split outliers)
- Raw trace <-> sample workbook ID cross-linkage reconciliation
- Companion MATLAB .m formula/constant summary & PDF paper excerpt extraction
- No-truncation sheet index + pre-filled /app/work/attribution_overrides_template.json
- Optional multi-panel diagnostic PNGs under /app/output/figures/ when matplotlib is available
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
    compute_paired_comparison,
    detect_available_tools,
    detect_table_header_row,
    extract_excel_sheets,
    extract_pdf_text,
    inspect_trace_shape,
    load_thresholds,
    modified_z,
    ols_trend,
    parse_case_and_contract,
    parse_delimited_with_preamble,
    parse_float,
    robust_summary,
    sha256_file,
    sniff_file,
    summarize_matlab_script,
    utc_now_iso,
    write_json,
)


GROUNDING_AND_AMBIGUITY_NOTICE = (
    "Grounding & anti-fabrication boundary: All trends, anomaly coordinates, trace shape features, "
    "and paired/batch diagnostics are computed strictly from actual supplied experimental files. "
    "Source unit, method, and threshold ambiguities are preserved verbatim; no wet-lab measurements, "
    "unlogged root causes, or missing replicates are fabricated."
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


def _analyze_tabular_dataset(
    source_file: str,
    sheet_name: str,
    raw_rows: List[List[str]],
    thresholds: Dict[str, Any],
) -> Dict[str, Any]:
    if not raw_rows:
        return {
            "source_file": source_file, "sheet": sheet_name, "header_row_1based": 1,
            "rows_count": 0, "headers": [], "columns": [], "trends": [],
            "anomalies": [], "batch_shifts": [], "paired_comparisons": [],
            "sample_ids": [], "ambiguities": [],
        }

    hdr_idx, headers, data_rows = detect_table_header_row(raw_rows)
    row_offset = hdr_idx + 2  # approximate 1-based row after header
    if len(raw_rows) - len(data_rows) > hdr_idx + 1:
        row_offset = len(raw_rows) - len(data_rows) + 1

    ocfg = thresholds.get("outlier_thresholds", {})
    bcfg = thresholds.get("batch_shift_thresholds", {})
    mod_z_thr = float(ocfg.get("modified_z_threshold", 3.5))
    iqr_mult = float(ocfg.get("tukey_iqr_multiplier", 1.5))
    iqr_ext = float(ocfg.get("tukey_iqr_extreme_multiplier", 3.0))
    min_pts = int(ocfg.get("min_points_for_robust_stats", 4))

    id_col_idx: Optional[int] = None
    split_col_idx: Optional[int] = None
    estimator_col_idx: Optional[int] = None
    group_col_indices: List[int] = []
    x_col_idx: Optional[int] = None
    numeric_cols: Dict[int, List[Tuple[int, float]]] = {}
    missing_counts: Dict[int, int] = {}
    ambiguities: List[Dict[str, Any]] = []
    sample_ids: List[str] = []

    for ci, h in enumerate(headers):
        hl = h.lower()
        vals: List[Tuple[int, float]] = []
        miss = 0
        str_vals = set()
        for ridx, r in enumerate(data_rows):
            raw_v = r[ci].strip() if ci < len(r) else ""
            if not raw_v or raw_v.lower() in ("na", "n/a", "nan", "null", "none", "-", "--", "nd", "blq", "bql"):
                miss += 1
                continue
            fv = parse_float(raw_v)
            if fv is not None:
                vals.append((ridx + row_offset, fv))
            else:
                str_vals.add(raw_v)
        missing_counts[ci] = miss

        if split_col_idx is None and any(k in hl for k in ("split", "fold", "seed", "cv_fold", "repeat")):
            split_col_idx = ci
        if estimator_col_idx is None and any(k in hl for k in ("estimator", "model", "classifier", "algorithm", "method")):
            estimator_col_idx = ci

        if len(vals) >= max(3, int(0.6 * max(1, len(data_rows) - miss))):
            numeric_cols[ci] = vals
            if x_col_idx is None and any(k in hl for k in ("time", "day", "hour", "min", "dose", "conc", "temp", "step", "cycle", "disp", "strain", "wavelength")):
                x_col_idx = ci
            if not re.search(r"(\([^)]+\)|\[[^\]]+\]|%|(?:_|\b)(?:ms|sec|min|hr|h|day|d|mm|cm|nm|kn|mpa|kpa|pa|mg|ug|ng|ml|ul|pct|score|acc|accuracy|f1|auc|rmse|mae|r2|ratio|index|count|id|fold|split|seed)\b)", hl):
                ambiguities.append({
                    "source_file": source_file,
                    "sheet": sheet_name,
                    "column": h,
                    "ambiguity_type": "missing_explicit_unit_in_header",
                    "note": f"Numeric column '{h}' has no explicit unit in header; verify unit from companion paper/metadata without guessing.",
                })
        else:
            if id_col_idx is None and any(k in hl for k in ("id", "sample", "specimen", "well", "trace", "file", "name", "code")):
                id_col_idx = ci
            if 2 <= len(str_vals) <= 24 and (
                any(k in hl for k in ("batch", "group", "arm", "treatment", "control", "estimator", "model", "method", "split", "fold", "channel", "plate", "operator", "condition", "species", "class", "lot"))
                or len(str_vals) <= 8
            ):
                group_col_indices.append(ci)

    if id_col_idx is not None:
        for r in data_rows:
            if id_col_idx < len(r) and r[id_col_idx].strip():
                sample_ids.append(r[id_col_idx].strip())

    col_summaries: List[Dict[str, Any]] = []
    trends: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []
    batch_shifts: List[Dict[str, Any]] = []
    paired_comparisons: List[Dict[str, Any]] = []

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

        # Trend vs x column
        if len(pairs) >= 4 and x_col_idx is not None and x_col_idx != ci and x_col_idx in numeric_cols:
            x_map = dict(numeric_cols[x_col_idx])
            px, py = [], []
            for rno, yv in pairs:
                if rno in x_map:
                    px.append(x_map[rno])
                    py.append(yv)
            if len(px) >= 4:
                tr = ols_trend(px, py)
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

        # Row-level outliers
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

        # Within-group scale group/batch/estimator shift detection
        for gi in group_col_indices:
            if gi == ci:
                continue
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
                    if not shifted and len(g_stats) == 2:
                        k2 = sorted(g_stats.keys())
                        gap_z = abs(g_stats[k2[0]]["median"] - g_stats[k2[1]]["median"]) / ref_scale
                        if gap_z >= thr_shift:
                            shifted.append({
                                "group": f"{k2[0]} vs {k2[1]}",
                                "group_n": g_stats[k2[0]]["n"] + g_stats[k2[1]]["n"],
                                "group_median": g_stats[k2[0]]["median"],
                                "comparison_median": g_stats[k2[1]]["median"],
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

        # Paired Split x Estimator analysis (e.g. 5-split / 2-estimator Iris experiment!)
        if split_col_idx is not None and estimator_col_idx is not None and ci not in (split_col_idx, estimator_col_idx):
            by_split_est: Dict[str, Dict[str, float]] = {}
            est_names = set()
            for rno, val in pairs:
                raw_row = data_rows[rno - row_offset]
                if split_col_idx < len(raw_row) and estimator_col_idx < len(raw_row):
                    sp = raw_row[split_col_idx].strip()
                    est = raw_row[estimator_col_idx].strip()
                    if sp and est:
                        by_split_est.setdefault(sp, {})[est] = val
                        est_names.add(est)
            sorted_ests = sorted(est_names)
            if len(sorted_ests) == 2:
                ea, eb = sorted_ests[0], sorted_ests[1]
                paired_rows = [
                    (sp, m[ea], m[eb])
                    for sp, m in sorted(by_split_est.items())
                    if ea in m and eb in m
                ]
                if len(paired_rows) >= 2:
                    pc = compute_paired_comparison(paired_rows, ea, eb)
                    pc.update({"source_file": source_file, "sheet": sheet_name, "metric": cname})
                    paired_comparisons.append(pc)
                    for ospl in pc.get("outlier_splits", []):
                        anomalies.append({
                            "source_file": source_file,
                            "sheet": sheet_name,
                            "locator": f"{sheet_name}:split={ospl['split']}",
                            "sample_id": ospl["split"],
                            "column": f"{cname} ({ea}-{eb})",
                            "observed_value": ospl["diff_a_minus_b"],
                            "baseline_median": pc["paired_diff_summary"]["median"],
                            "baseline_mad": pc["paired_diff_summary"]["mad"],
                            "modified_z": ospl["diff_mod_z"],
                            "threshold_used": "|paired_diff_mod_z|>=3.5",
                            "anomaly_type": "paired_split_outlier",
                            "severity": "moderate",
                        })

    return {
        "source_file": source_file,
        "sheet": sheet_name,
        "header_row_1based": hdr_idx + 1,
        "rows_count": len(data_rows),
        "headers": headers,
        "columns": col_summaries,
        "trends": trends,
        "anomalies": anomalies[:150],
        "batch_shifts": batch_shifts,
        "paired_comparisons": paired_comparisons,
        "sample_ids": sample_ids[:500],
        "ambiguities": ambiguities[:40],
    }


def _analyze_trace_cohort(trace_records: List[Dict[str, Any]], thresholds: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if not trace_records:
        return {}, []
    ocfg = thresholds.get("outlier_thresholds", {})
    tcfg = thresholds.get("trace_shape_thresholds", {})
    mod_z_thr = float(ocfg.get("modified_z_threshold", 3.5))

    metrics = ("peak_y", "peak_x", "auc_trapz", "n_points", "initial_slope", "post_peak_drop_ratio", "y_sd")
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
        sid = tr.get("specimen_id") or pathlib.Path(sf).stem
        for flg in feat.get("shape_flags", []):
            anomalies.append({
                "source_file": sf,
                "sheet": "raw_trace",
                "locator": f"{sf}:n_points={feat.get('n_points')}",
                "sample_id": sid,
                "column": "trace_shape",
                "observed_value": feat.get("peak_y"),
                "baseline_median": cohort_stats.get("peak_y", {}).get("median"),
                "threshold_used": "trace_shape_rules",
                "anomaly_type": "trace_shape_anomaly",
                "detail": flg,
                "severity": "severe" if ("FLATLINE" in flg or "SATURATION" in flg) else "moderate",
            })
        if med_npts >= 10 and feat.get("n_points", 0) < med_npts * short_ratio:
            anomalies.append({
                "source_file": sf,
                "sheet": "raw_trace",
                "locator": f"{sf}:rows=1..{feat.get('n_points')}",
                "sample_id": sid,
                "column": "n_points",
                "observed_value": feat.get("n_points"),
                "baseline_median": med_npts,
                "threshold_used": f"n_points < {short_ratio} * cohort_median_n_points",
                "anomaly_type": "truncated_trace",
                "severity": "severe",
            })
        for m in ("peak_y", "auc_trapz", "peak_x", "initial_slope"):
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
                    "sample_id": sid,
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
        "preamble_traces_count": sum(1 for t in trace_records if t.get("preamble_lines_count", 0) > 1),
        "cohort_feature_stats": cohort_stats,
        "trace_anomalies_count": len(anomalies),
    }, anomalies[:200]


def _reconcile_trace_workbook_linkage(
    trace_records: List[Dict[str, Any]],
    table_reports: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Cross-link raw trace filenames/specimen_ids against workbook sample_id columns."""
    if not trace_records or not table_reports:
        return {}
    trace_ids = {}
    for tr in trace_records:
        stem = pathlib.Path(tr["source_file"]).stem
        sid = tr.get("specimen_id") or stem
        trace_ids[sid.lower()] = tr["source_file"]
        trace_ids[stem.lower()] = tr["source_file"]

    wb_ids = set()
    for rep in table_reports:
        for s in rep.get("sample_ids", []):
            wb_ids.add(s.lower())
    if not wb_ids:
        return {}

    trace_stems = {pathlib.Path(tr["source_file"]).stem.lower() for tr in trace_records}
    trace_specs = {(tr.get("specimen_id") or pathlib.Path(tr["source_file"]).stem).lower() for tr in trace_records}
    matched = sorted((trace_stems | trace_specs) & wb_ids)
    traces_missing_in_wb = sorted(s for s in trace_specs if s not in wb_ids and pathlib.Path(trace_ids.get(s, "")).stem.lower() not in wb_ids)
    wb_missing_trace = sorted(w for w in wb_ids if w not in trace_stems and w not in trace_specs)
    return {
        "trace_count": len(trace_records),
        "workbook_sample_id_count": len(wb_ids),
        "matched_count": len(matched),
        "traces_missing_from_workbook_sample": traces_missing_in_wb[:25],
        "workbook_samples_missing_trace_sample": wb_missing_trace[:25],
    }


def _maybe_render_diagnostic_plots(
    output_dir: pathlib.Path,
    trace_records: List[Dict[str, Any]],
    paired_comparisons: List[Dict[str, Any]],
) -> List[str]:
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
            fig, ax = plt.subplots(figsize=(8.0, 4.0), dpi=150)
            xs = list(range(1, len(vals) + 1))
            summ = robust_summary(vals)
            ax.scatter(xs, vals, s=18, alpha=0.75, label="Trace peak_y")
            ax.axhline(summ["median"], color="#1f77b4", linestyle="--", linewidth=1.2, label=f"Median={summ['median']:.3g}")
            if summ["mad"] > 1e-12:
                band = 3.5 * summ["mad"] / 0.67448975
                ax.axhspan(summ["median"] - band, summ["median"] + band, color="#1f77b4", alpha=0.10, label="|Mod Z|<3.5 band")
            ax.set_title(f"Raw Trace Cohort Peak Diagnostic (n={len(vals)})")
            ax.set_xlabel("Trace Index")
            ax.set_ylabel("Peak Y (source units)")
            ax.legend(fontsize=8)
            ax.grid(True, alpha=0.25)
            out_p = fig_dir / "trace_cohort_peaks.png"
            fig.tight_layout()
            fig.savefig(out_p)
            plt.close(fig)
            rendered.append("figures/trace_cohort_peaks.png")

    if paired_comparisons:
        fig_dir.mkdir(parents=True, exist_ok=True)
        pc = paired_comparisons[0]
        per = pc.get("per_split") or []
        if per:
            la, lb = pc["label_a"], pc["label_b"]
            fig, ax = plt.subplots(figsize=(7.0, 3.8), dpi=150)
            x_idx = list(range(len(per)))
            ax.plot(x_idx, [p[la] for p in per], marker="o", label=la)
            ax.plot(x_idx, [p[lb] for p in per], marker="s", label=lb)
            ax.set_xticks(x_idx)
            ax.set_xticklabels([p["split"] for p in per], rotation=20, fontsize=8)
            ax.set_title(f"Paired Split Comparison: {pc['metric']} ({la} vs {lb})")
            ax.set_ylabel(pc["metric"])
            ax.legend(fontsize=8)
            ax.grid(True, alpha=0.25)
            out_p = fig_dir / "paired_split_comparison.png"
            fig.tight_layout()
            fig.savefig(out_p)
            plt.close(fig)
            rendered.append("figures/paired_split_comparison.png")

    return rendered


def _build_initial_causes_and_actions(
    anomalies: List[Dict[str, Any]],
    batch_shifts: List[Dict[str, Any]],
    paired_comparisons: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    causes: List[Dict[str, Any]] = []
    vsteps: List[Dict[str, Any]] = []
    followups: List[Dict[str, Any]] = []

    shape_anoms = [a for a in anomalies if a.get("anomaly_type") in ("trace_shape_anomaly", "truncated_trace")]
    row_anoms = [a for a in anomalies if a.get("anomaly_type") in ("numeric_row_outlier", "cohort_trace_outlier", "paired_split_outlier")]

    if shape_anoms:
        causes.append({
            "cause_id": "C001",
            "rank": 1,
            "hypothesis": "Sensor dropout, clipping/saturation, baseline tare offset, or early-aborted acquisition on flagged raw traces",
            "evidence_strength": "strong_support",
            "supporting_evidence": [f"{a['locator']}: {a.get('detail', a['anomaly_type'])}" for a in shape_anoms[:8]],
            "excluding_or_counter_evidence": ["Non-flagged traces in the same cohort show normal dynamic range; raw files alone cannot distinguish hardware fault from specimen slip without instrument logs."],
            "correlation_vs_causation_risk": "Signal clipping/truncation establishes a recorded data anomaly, not yet proven physical root cause (transducer ceiling vs operator abort vs specimen slip).",
            "discriminating_test": "Inspect instrument gain/load-cell ceiling, tare zeroing logs, and companion MATLAB preprocessing/trimming criteria on the flagged trace IDs.",
        })
        vsteps.append({
            "step_id": "V001",
            "linked_cause_id": "C001",
            "action": f"Re-open raw trace files {[a['source_file'] for a in shape_anoms[:5]]}, verify preamble sensor range & baseline tare values, and reconcile against MATLAB script filters.",
            "expected_outcome": "Confirms whether flagged traces suffered clipping, dropout, or early stop before deciding exclusion vs sensitivity bracketing.",
        })
        followups.append({
            "exp_id": "E001",
            "linked_cause_id": "C001",
            "proposal": "Repeat flagged conditions with verified transducer range headroom and logged pre-test tare zeroing.",
            "confirmation_required": "Confirm spare specimens, calibration certificate, and load-cell range before repeating.",
        })

    if paired_comparisons:
        pc0 = paired_comparisons[0]
        cid = f"C{len(causes)+1:03d}"
        causes.append({
            "cause_id": cid,
            "rank": len(causes) + 1,
            "hypothesis": f"Systematic paired performance divergence between {pc0['label_a']} and {pc0['label_b']} on '{pc0['metric']}' across {pc0['n_splits']} splits",
            "evidence_strength": "strong_support" if pc0["sign_consistency_pct"] >= 80.0 else "moderate_support",
            "supporting_evidence": [
                f"{pc0['source_file']}@{pc0['sheet']} ({pc0['metric']}): mean diff={pc0['paired_diff_summary']['mean']}, wins={pc0['wins_a']}:{pc0['wins_b']} (ties={pc0['ties']}), paired t({pc0['paired_df']})={pc0['paired_t']}, p={pc0['paired_p_two_tailed']}."
            ],
            "excluding_or_counter_evidence": ["Performance gap may reflect hyperparameter/preprocessing differences or class-imbalance sensitivity rather than intrinsic estimator superiority."],
            "correlation_vs_causation_risk": "Observed paired split difference does not isolate which algorithmic hyperparameter or feature scaling step drove the gap without ablation.",
            "discriminating_test": "Verify identical train/test fold indices, feature scaling, and hyperparameter tuning budgets for both estimators across all splits.",
        })
        vsteps.append({
            "step_id": f"V{len(vsteps)+1:03d}",
            "linked_cause_id": cid,
            "action": f"Audit per-split rows in {pc0['source_file']}@{pc0['sheet']} for '{pc0['metric']}' across all {pc0['n_splits']} splits and check whether any single split accounts for excess variance.",
            "expected_outcome": "Verifies whether estimator divergence is uniform across splits or concentrated in specific fold partitions.",
        })
        followups.append({
            "exp_id": f"E{len(followups)+1:03d}",
            "linked_cause_id": cid,
            "proposal": "Run controlled nested cross-validation with matched preprocessing and expanded random seeds/splits to bound generalization uncertainty.",
            "confirmation_required": "Confirm split generation seed protocol and compute budget.",
        })

    if batch_shifts and not paired_comparisons:
        bs0 = batch_shifts[0]
        cid = f"C{len(causes)+1:03d}"
        causes.append({
            "cause_id": cid,
            "rank": len(causes) + 1,
            "hypothesis": f"Systematic group/batch shift along '{bs0['grouping_column']}' affecting '{bs0['metric']}'",
            "evidence_strength": "moderate_support",
            "supporting_evidence": [f"{b['source_file']}@{b['sheet']} ({b['metric']} by {b['grouping_column']}): shifted={b['shifted_groups']}" for b in batch_shifts[:5]],
            "excluding_or_counter_evidence": ["If grouping column reflects an intended treatment/formulation arm rather than nuisance batch, shift represents expected response."],
            "correlation_vs_causation_risk": "Group median divergence is statistical association; verify from protocol/paper whether grouping factor is nuisance batch or experimental arm.",
            "discriminating_test": "Compare internal standards / QC controls across batches and verify lot/calibration dates.",
        })
        vsteps.append({
            "step_id": f"V{len(vsteps)+1:03d}",
            "linked_cause_id": cid,
            "action": f"Stratify '{bs0['metric']}' by '{bs0['grouping_column']}' in {bs0['source_file']}@{bs0['sheet']} using slice_helper.py and inspect QC control rows.",
            "expected_outcome": "Separates systematic reagent/instrument batch drift from intended experimental arm effects.",
        })
        followups.append({
            "exp_id": f"E{len(followups)+1:03d}",
            "linked_cause_id": cid,
            "proposal": "Add cross-batch reference standards and randomized block allocation in the confirmatory run.",
            "confirmation_required": "Verify reference standard stock and batch capacity.",
        })

    if row_anoms:
        cid = f"C{len(causes)+1:03d}"
        causes.append({
            "cause_id": cid,
            "rank": len(causes) + 1,
            "hypothesis": "Isolated specimen heterogeneity, decimal/unit entry error, or tail event on flagged rows/traces",
            "evidence_strength": "moderate_support",
            "supporting_evidence": [f"{a['locator']} ({a['column']}={a['observed_value']} vs median={a['baseline_median']}, modZ={a.get('modified_z')})" for a in row_anoms[:6]],
            "excluding_or_counter_evidence": ["Genuine heavy-tailed mechanical or assay responses can exceed |Mod Z|>=3.5 without error; outlier flagging alone does not justify deletion."],
            "correlation_vs_causation_risk": "Statistical extremeness does not prove transcription error; removing valid extreme points biases summary estimates.",
            "discriminating_test": "Check raw source sheets/units for 10x/1000x scaling errors and report sensitivity summaries with and without flagged observations.",
        })
        vsteps.append({
            "step_id": f"V{len(vsteps)+1:03d}",
            "linked_cause_id": cid,
            "action": f"Inspect exact raw values and units at {[a['locator'] for a in row_anoms[:5]]} and run slice_helper.py --exclude-rows sensitivity analysis.",
            "expected_outcome": "Quantifies impact of flagged observations on primary trend/median estimates.",
        })
        followups.append({
            "exp_id": f"E{len(followups)+1:03d}",
            "linked_cause_id": cid,
            "proposal": "Collect targeted technical/biological replicates around flagged conditions to test reproducibility.",
            "confirmation_required": "Confirm sample supply and protocol parity.",
        })

    if not causes:
        causes.append({
            "cause_id": "C001",
            "rank": 1,
            "hypothesis": "No statistical anomalies exceeded deterministic thresholds; variation consistent with baseline dispersion (pending Stage 2 domain check)",
            "evidence_strength": "weak_or_ambiguous",
            "supporting_evidence": ["Zero points exceeded |Modified Z|>=3.5 or Tukey 3*IQR fences in automated scan."],
            "excluding_or_counter_evidence": ["Low replicate counts (n<4) or unparsed figures/logs may mask domain-specific threshold breaches."],
            "correlation_vs_causation_risk": "Absence of statistical outliers does not guarantee protocol compliance or control adequacy.",
            "discriminating_test": "Cross-check companion paper/protocol pass-fail criteria against all extracted sheet summaries.",
        })
        vsteps.append({
            "step_id": "V001",
            "linked_cause_id": "C001",
            "action": "Cross-check companion paper/protocol thresholds and control baselines against every extracted sheet summary.",
            "expected_outcome": "Confirms whether subtle domain-specific anomalies exist below |Mod Z|=3.5.",
        })
        followups.append({
            "exp_id": "E001",
            "linked_cause_id": "C001",
            "proposal": "Plan confirmatory replicates if current n<4 or control arms are incomplete.",
            "confirmation_required": "Confirm target replicate count and control design.",
        })

    return causes, vsteps, followups


def _render_dossier(
    contract: Dict[str, Any],
    inventory: List[Dict[str, Any]],
    table_reports: List[Dict[str, Any]],
    trace_cohort: Dict[str, Any],
    linkage: Dict[str, Any],
    matlab_summaries: List[Dict[str, Any]],
    pdf_summaries: List[Dict[str, Any]],
    paired_comparisons: List[Dict[str, Any]],
    anomalies: List[Dict[str, Any]],
    batch_shifts: List[Dict[str, Any]],
    ambiguities: List[Dict[str, Any]],
    exceptions: List[Dict[str, Any]],
    figures: List[str],
) -> str:
    lines: List[str] = [
        f"# Stage 2 Experimental Result & Anomaly Attribution Dossier — `{contract['case_id']}` (v2.0)",
        "",
        f"- **Generated (UTC)**: `{utc_now_iso()}`",
        f"- **Dynamic Output Contract Fields**: `{contract['output_contract_fields']}`",
        f"- **Files**: `{len(inventory)}` | **Tables/Sheets**: `{len(table_reports)}` | **Raw Traces**: `{trace_cohort.get('trace_count', 0)}` (preamble traces: `{trace_cohort.get('preamble_traces_count', 0)}`)",
        f"- **Anomalies**: `{len(anomalies)}` | **Paired Split Comparisons**: `{len(paired_comparisons)}` | **Batch/Group Shifts**: `{len(batch_shifts)}` | **Source Ambiguities**: `{len(ambiguities)}` | **Figures**: `{figures}`",
        f"- **Pre-filled Override Template Ready**: `/app/work/attribution_overrides_template.json` (copy/edit to `/app/work/attribution_overrides.json`)",
        "",
        "## 1. Input Inventory & Companion Scripts/Papers",
    ]
    by_ext: Dict[str, int] = {}
    for item in inventory:
        e = item["ext"] or "(no_ext)"
        by_ext[e] = by_ext.get(e, 0) + 1
    lines.append(f"- File counts by extension: `{by_ext}`")
    if exceptions:
        lines.append("\n### Unreadable / Corrupt Exceptions")
        for ex in exceptions[:20]:
            lines.append(f"- **{ex.get('error_code')}** (`{ex.get('path')}`): {ex.get('detail')}")
    if matlab_summaries:
        lines.append("\n### Companion MATLAB Scripts (`.m`)")
        for ms in matlab_summaries:
            lines.append(f"- `{ms['source_file']}` ({ms['line_count']} lines) | funcs=`{ms['functions'][:4]}` | refs=`{ms['referenced_files'][:8]}`")
            for a in ms["key_assignments_and_formulas"][:10]:
                lines.append(f"  - `{a}`")
    if pdf_summaries:
        lines.append("\n### Companion Paper PDFs")
        for ps in pdf_summaries:
            lines.append(f"- `{ps['source_file']}` ({ps['chars']} chars via `{ps['method']}`): `{ps['excerpt'][:300].replace(chr(10), ' ')}`")
    if linkage:
        lines.append("\n### Raw Trace <-> Workbook Sample ID Linkage")
        lines.append(f"- `{json.dumps(linkage, ensure_ascii=False)}`")

    if trace_cohort:
        lines.append("\n## 2. Raw Trace Cohort Summary")
        lines.append("```json")
        lines.append(json.dumps(trace_cohort, ensure_ascii=False, indent=2))
        lines.append("```")

    if paired_comparisons:
        lines.append("\n## 3. Paired Split × Estimator Comparisons")
        for pc in paired_comparisons:
            lines.append(
                f"- `{pc['source_file']}@{pc['sheet']}` metric=`{pc['metric']}` (`{pc['label_a']}` vs `{pc['label_b']}`, n={pc['n_splits']} splits): "
                f"mean_diff=`{pc['paired_diff_summary']['mean']}`, median_diff=`{pc['paired_diff_summary']['median']}`, "
                f"wins=`{pc['wins_a']}:{pc['wins_b']}` (ties={pc['ties']}), paired_t({pc['paired_df']})=`{pc['paired_t']}`, p=`{pc['paired_p_two_tailed']}`"
            )

    lines.append("\n## 4. Complete Multi-Sheet / Tabular Index (All Sheets Listed)")
    for tr in table_reports:
        lines.append(f"\n### `{tr['source_file']}` — Sheet `{tr['sheet']}` (header row `{tr['header_row_1based']}`, `{tr['rows_count']}` data rows)")
        lines.append(f"- Headers ({len(tr['headers'])}): `{tr['headers']}`")
        for c in tr["columns"][:16]:
            lines.append(
                f"  - `{c['column']}`: n={c['stats'].get('n')}, med={c['stats'].get('median')}, IQR={c['stats'].get('iqr')}, MAD={c['stats'].get('mad')}, range=[{c['stats'].get('min')}, {c['stats'].get('max')}], miss={c['missing_count']}"
            )
        for t in tr["trends"][:6]:
            lines.append(f"  - Trend `{t['y_variable']} vs {t['x_variable']}`: `{t['direction']}`, slope=`{t['slope']}`, R2=`{t['r2']}`, rho=`{t['spearman_rho']}`, peak=({t['peak_x']}, {t['peak_y']})")

    lines.append("\n## 5. Top Detected Anomalies & Group/Batch Shifts")
    for a in anomalies[:40]:
        lines.append(f"- **[{a['severity']}/{a['anomaly_type']}]** `{a['locator']}` (`{a['column']}`={a['observed_value']}, base={a.get('baseline_median')}, modZ={a.get('modified_z')}, detail={a.get('detail', '')})")
    for b in batch_shifts[:20]:
        lines.append(f"- **[batch_shift]** `{b['source_file']}@{b['sheet']}` metric=`{b['metric']}` by `{b['grouping_column']}`: shifted={b['shifted_groups']}")

    return "\n".join(lines) + "\n"


def run_engine(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "audit_log.jsonl"
    if log_path.exists():
        log_path.unlink()

    tools = detect_available_tools()
    thresholds = load_thresholds()
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "engine_v2_start", "input_dir": str(input_dir), "tools": tools})

    contract = parse_case_and_contract(input_dir)
    all_files, dir_excs = _walk_input(input_dir)
    file_excs: List[Dict[str, Any]] = list(dir_excs)
    inventory: List[Dict[str, Any]] = []
    table_reports: List[Dict[str, Any]] = []
    trace_records: List[Dict[str, Any]] = []
    matlab_summaries: List[Dict[str, Any]] = []
    pdf_summaries: List[Dict[str, Any]] = []
    all_trends: List[Dict[str, Any]] = []
    all_anomalies: List[Dict[str, Any]] = []
    all_batch_shifts: List[Dict[str, Any]] = []
    all_paired: List[Dict[str, Any]] = []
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

        if dtype in ("xlsx", "xls"):
            sheets, err = extract_excel_sheets(fp)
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
                    all_paired.extend(rep["paired_comparisons"])
                    all_ambiguities.extend(rep["ambiguities"])
        elif dtype in ("csv", "tsv", "dat") or (dtype == "text" and sn["ext"] in (".txt", ".asc")):
            parsed = parse_delimited_with_preamble(fp)
            if not parsed["ok"] and str(parsed.get("error", "")).startswith("ERR_"):
                rec["parse_status"] = "error"
                rec["error_code"] = parsed["error"]
                file_excs.append({"error_code": parsed["error"], "path": rel, "detail": parsed["error"]})
            elif parsed["rows"]:
                if parsed["is_trace"]:
                    xs, ys = [], []
                    for r in parsed["rows"][1:]:
                        if len(r) >= 2:
                            fx, fy = parse_float(r[0]), parse_float(r[1])
                            if fx is not None and fy is not None:
                                xs.append(fx)
                                ys.append(fy)
                    feat = inspect_trace_shape(xs, ys, thresholds)
                    spec_id = (
                        parsed["preamble"].get("Specimen ID")
                        or parsed["preamble"].get("Sample ID")
                        or parsed["preamble"].get("Specimen")
                        or pathlib.Path(rel).stem
                    )
                    trace_records.append({
                        "source_file": rel,
                        "specimen_id": spec_id,
                        "headers": parsed["headers"],
                        "preamble": parsed["preamble"],
                        "preamble_lines_count": parsed["preamble_lines_count"],
                        "features": feat,
                    })
                elif len(parsed["rows"]) >= 3 and len(parsed["rows"][0]) >= 2:
                    rep = _analyze_tabular_dataset(rel, fp.name, parsed["rows"], thresholds)
                    table_reports.append(rep)
                    all_trends.extend(rep["trends"])
                    all_anomalies.extend(rep["anomalies"])
                    all_batch_shifts.extend(rep["batch_shifts"])
                    all_paired.extend(rep["paired_comparisons"])
                    all_ambiguities.extend(rep["ambiguities"])
        elif dtype == "matlab_script":
            matlab_summaries.append(summarize_matlab_script(fp, rel))
        elif dtype == "pdf":
            txt, method, err = extract_pdf_text(fp)
            if err:
                rec["parse_status"] = "scanned_or_no_text" if err == "ERR_SCANNED_NO_TEXT" else "error"
                rec["error_code"] = err
                file_excs.append({"error_code": err, "path": rel, "detail": f"PDF extraction via {method}: {err}"})
            else:
                pdf_summaries.append({"source_file": rel, "method": method, "chars": len(txt), "excerpt": txt[:2000]})
        elif dtype == "mat":
            try:
                from scipy.io import loadmat  # type: ignore
                mdata = loadmat(str(fp))
                rec["mat_keys"] = [k for k in mdata.keys() if not k.startswith("__")][:25]
            except Exception as exc:
                rec["error_code"] = "WARN_MAT_INSPECT_SKIPPED"
                rec["error_detail"] = str(exc)

        inventory.append(rec)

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

    for idx, a in enumerate(all_anomalies, 1):
        a.setdefault("anomaly_id", f"A{idx:03d}")

    linkage = _reconcile_trace_workbook_linkage(trace_records, table_reports)
    causes, vsteps, followups = _build_initial_causes_and_actions(all_anomalies, all_batch_shifts, all_paired)
    figures = _maybe_render_diagnostic_plots(output_dir, trace_records, all_paired)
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
            "paired_comparisons_count": len(all_paired),
            "trends_count": len(all_trends),
            "anomalies_count": len(all_anomalies),
            "batch_shifts_count": len(all_batch_shifts),
            "unreadable_or_corrupt_files": unreadable_cnt,
            "rendered_figures": figures,
        },
        "trends": all_trends,
        "anomalies": all_anomalies,
        "paired_split_comparisons": all_paired,
        "batch_and_group_shifts": all_batch_shifts,
        "trace_cohort_summary": trace_cohort,
        "trace_workbook_linkage": linkage,
        "matlab_script_summaries": matlab_summaries,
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
            {"ts": utc_now_iso(), "stage": "stage1_deterministic_engine_v2", "description": f"Analyzed {len(inventory)} files ({len(table_reports)} tables/sheets, {trace_cohort.get('trace_count', 0)} raw traces, {len(all_paired)} paired comparisons)."}
        ],
        "verification": {"overall_pass": False, "note": "Pending Stage 3 finalize_and_verify.py"},
    }

    custom_scaffold: Dict[str, Any] = {}
    for cf in contract["output_contract_fields"]:
        if cf not in early_result:
            early_result[cf] = None
            custom_scaffold[cf] = f"TODO: populate {cf} grounded in actual input files"

    # Pre-filled Stage 2 override template for zero-friction Harness convergence
    override_template = {
        "case_status_override": "partial" if unreadable_cnt > 0 else "completed",
        "executive_summary": "TODO: concise grounded synthesis of trends, anomalies, ranked causes, verification checklist, and follow-up plan.",
        "candidate_causes": causes,
        "verification_steps": vsteps,
        "followup_experiments": followups,
        "six_elements_crossref": six_crossref,
        "extra_source_ambiguities": [],
        "custom_output_contract_fields": custom_scaffold,
        "uncertainty": [
            {"item": ex["path"], "reason": f"{ex['error_code']}: {ex['detail']}", "impact": "Unreadable source"}
            for ex in file_excs
        ],
        "change_records": [{"stage": "stage2_domain_attribution", "description": "Refined domain causes, 6 elements, and custom contract fields."}],
    }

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
    write_json(work_dir / "attribution_overrides_template.json", override_template)
    write_json(output_dir / "result.json", early_result)
    (work_dir / "anomaly_dossier.md").write_text(
        _render_dossier(contract, inventory, table_reports, trace_cohort, linkage, matlab_summaries, pdf_summaries, all_paired, all_anomalies, all_batch_shifts, all_ambiguities, file_excs, figures),
        encoding="utf-8",
    )
    append_jsonl(log_path, {"ts": utc_now_iso(), "event": "stage1_v2_complete", "case_id": contract["case_id"], "anomalies": len(all_anomalies)})
    return engine_state


def main() -> int:
    ap = argparse.ArgumentParser(description="Stage 1 v2.0 deterministic experimental anomaly diagnostic engine.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    st = run_engine(pathlib.Path(args.input), pathlib.Path(args.work), pathlib.Path(args.output))
    print(json.dumps({"status": "stage1_v2_ok", "case_id": st["contract"]["case_id"], "summary": st["early_result"]["summary"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
