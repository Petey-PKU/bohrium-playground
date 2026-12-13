#!/usr/bin/env python3
"""Shared pure-stdlib multi-format loader (CSV/TSV/preamble traces/multi-header XLSX/XLS/JSON/PDF/MD/MATLAB)
and deterministic robust statistical, curve/trace, and paired-split primitives
for experiment-anomaly-attributor v2.0 (challenge-8354c69a)."""

from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import io
import json
import math
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile


SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent

SIX_ELEMENTS: List[Tuple[str, str]] = [
    ("hypotheses_and_variables", "假设与变量"),
    ("controls", "对照组"),
    ("equipment_and_materials", "设备与材料"),
    ("timeline_cost", "时间与成本"),
    ("parameter_ranges", "参数范围"),
    ("risks_and_anomalies", "风险与异常"),
]

VALID_EVIDENCE_STRENGTH = {
    "strong_support",
    "moderate_support",
    "weak_or_ambiguous",
    "excluded",
    "unverifiable_missing_log",
}


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def load_thresholds() -> Dict[str, Any]:
    tp = SKILL_ROOT / "templates" / "anomaly_thresholds.json"
    if tp.is_file():
        return json.loads(tp.read_text(encoding="utf-8"))
    return {
        "outlier_thresholds": {"modified_z_threshold": 3.5, "modified_z_severe_threshold": 5.0, "tukey_iqr_multiplier": 1.5, "tukey_iqr_extreme_multiplier": 3.0, "min_points_for_robust_stats": 4},
        "trace_shape_thresholds": {"flatline_std_epsilon": 1e-12, "saturation_tail_fraction": 0.10, "spike_diff_mad_multiplier": 8.0, "short_trace_median_ratio": 0.50, "missing_fraction_warning": 0.05},
        "batch_shift_thresholds": {"min_groups": 2, "min_group_size": 2, "group_median_mad_shift_threshold": 2.5},
    }


def detect_available_tools() -> Dict[str, Any]:
    mods = {}
    for m in ("numpy", "scipy", "pandas", "openpyxl", "xlrd", "matplotlib", "fitz", "pypdf"):
        try:
            __import__(m)
            mods[m] = True
        except Exception:
            mods[m] = False
    bins = {b: bool(shutil.which(b)) for b in ("pdftotext", "pdftoppm", "tesseract")}
    return {"python_version": sys.version.split()[0], "python_modules": mods, "cli_binaries": bins}


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    s = str(val).strip().replace(",", "").replace("−", "-")
    if not s or s.lower() in ("na", "n/a", "nan", "null", "none", "-", "--", "nd", "blq", "uloq", "lloq", "inf", "-inf", "bql"):
        return None
    try:
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Pure-Python Special Function (for exact paired t-test p-values)
# ---------------------------------------------------------------------------

def _betacf(a: float, b: float, x: float) -> float:
    fpmin = 1.0e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1.0 / (fpmin if abs(d) < fpmin else d)
    h = d
    for m in range(1, 250):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (fpmin if abs(d) < fpmin else d)
        c = 1.0 + aa / c
        c = fpmin if abs(c) < fpmin else c
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3.0e-13:
            break
    return h


def two_tailed_t_p(t_val: float, df: float) -> float:
    if df <= 0:
        return 1.0
    x = df / (df + t_val * t_val)
    a, b = 0.5 * df, 0.5
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    bt = math.exp(log_bt) if log_bt > -700 else 0.0
    if x < (a + 1.0) / (a + b + 2.0):
        return max(0.0, min(1.0, bt * _betacf(a, b, x) / a))
    return max(0.0, min(1.0, 1.0 - bt * _betacf(b, a, 1.0 - x) / b))


# ---------------------------------------------------------------------------
# Pure-Python Robust Statistics, Trend & Curve Diagnostics
# ---------------------------------------------------------------------------

def percentile_sorted(vals: List[float], p: float) -> float:
    n = len(vals)
    if n == 0:
        return 0.0
    if n == 1:
        return vals[0]
    pos = (p / 100.0) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    return vals[lo] if lo == hi else (vals[lo] + (pos - lo) * (vals[hi] - vals[lo]))


def robust_summary(values: List[float]) -> Dict[str, Any]:
    n = len(values)
    if n == 0:
        return {"n": 0}
    sv = sorted(values)
    mean = sum(sv) / n
    var = sum((x - mean) ** 2 for x in sv) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(max(0.0, var))
    q1 = percentile_sorted(sv, 25.0)
    med = percentile_sorted(sv, 50.0)
    q3 = percentile_sorted(sv, 75.0)
    iqr = q3 - q1
    abs_devs = sorted(abs(x - med) for x in sv)
    mad = percentile_sorted(abs_devs, 50.0)
    cv = (sd / abs(mean)) if abs(mean) > 1e-12 else None
    return {
        "n": n,
        "min": round(sv[0], 6),
        "q1": round(q1, 6),
        "median": round(med, 6),
        "q3": round(q3, 6),
        "max": round(sv[-1], 6),
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "iqr": round(iqr, 6),
        "mad": round(mad, 6),
        "cv": round(cv, 6) if cv is not None else None,
    }


def modified_z(val: float, med: float, mad: float) -> Optional[float]:
    if mad <= 1e-12:
        return None
    return 0.67448975 * (val - med) / mad


def ols_trend(xs: List[float], ys: List[float]) -> Dict[str, Any]:
    n = min(len(xs), len(ys))
    if n < 3:
        return {"n": n, "direction": "insufficient_points", "slope": None, "r2": None, "spearman_rho": None}
    mx = sum(xs[:n]) / n
    my = sum(ys[:n]) / n
    sxx = sum((xs[i] - mx) ** 2 for i in range(n))
    syy = sum((ys[i] - my) ** 2 for i in range(n))
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    if sxx <= 1e-15:
        return {"n": n, "direction": "constant_x", "slope": None, "r2": None, "spearman_rho": None}
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = (sxy * sxy) / (sxx * syy) if syy > 1e-15 else 0.0

    def rank_list(arr: List[float]) -> List[float]:
        order = sorted(range(n), key=lambda i: arr[i])
        ranks = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and arr[order[j + 1]] == arr[order[i]]:
                j += 1
            avg_r = 0.5 * (i + j) + 1.0
            for k in range(i, j + 1):
                ranks[order[k]] = avg_r
            i = j + 1
        return ranks

    rx, ry = rank_list(xs[:n]), rank_list(ys[:n])
    mrx, mry = sum(rx) / n, sum(ry) / n
    srxx = sum((rx[i] - mrx) ** 2 for i in range(n))
    sryy = sum((ry[i] - mry) ** 2 for i in range(n))
    srxy = sum((rx[i] - mrx) * (ry[i] - mry) for i in range(n))
    rho = (srxy / math.sqrt(srxx * sryy)) if (srxx > 1e-15 and sryy > 1e-15) else 0.0

    if abs(rho) < 0.15 and r2 < 0.05:
        direction = "flat_or_no_monotonic_trend"
    elif rho >= 0.15:
        direction = "increasing"
    elif rho <= -0.15:
        direction = "decreasing"
    else:
        direction = "non_monotonic_or_mixed"

    max_y, min_y = max(ys[:n]), min(ys[:n])
    peak_idx = ys[:n].index(max_y)
    span = max_y - min_y
    tail_span = max(ys[int(0.8 * n):n]) - min(ys[int(0.8 * n):n]) if n >= 5 else span
    plateau_like = (span > 1e-12) and (tail_span / span < 0.05) and (n >= 6)

    return {
        "n": n,
        "x_interval": [round(min(xs[:n]), 6), round(max(xs[:n]), 6)],
        "y_range": [round(min_y, 6), round(max_y, 6)],
        "peak_index": peak_idx,
        "peak_x": round(xs[peak_idx], 6),
        "peak_y": round(max_y, 6),
        "slope": round(slope, 6),
        "intercept": round(intercept, 6),
        "r2": round(r2, 4),
        "spearman_rho": round(rho, 4),
        "direction": direction,
        "tail_plateau_detected": plateau_like,
    }


def inspect_trace_shape(xs: List[float], ys: List[float], thresholds: Dict[str, Any]) -> Dict[str, Any]:
    """Extract mechanical/physical curve features & shape anomalies for a single raw trace."""
    tcfg = thresholds.get("trace_shape_thresholds", {})
    n = min(len(xs), len(ys))
    if n == 0:
        return {"n_points": 0, "shape_flags": ["EMPTY_TRACE"]}

    summ = robust_summary(ys[:n])
    flags: List[str] = []

    if summ["sd"] <= tcfg.get("flatline_std_epsilon", 1e-12) and n >= 3:
        flags.append("FLATLINE_ZERO_VARIANCE")

    non_mono = sum(1 for i in range(1, n) if xs[i] < xs[i - 1])
    if non_mono > max(1, int(0.05 * n)):
        flags.append("NON_MONOTONIC_INDEPENDENT_AXIS")

    span = summ["max"] - summ["min"]
    if n >= 10 and span > 1e-12:
        tol = 1e-9 * max(1.0, abs(summ["max"]))
        at_max = sum(1 for y in ys[:n] if abs(y - summ["max"]) <= tol)
        at_min = sum(1 for y in ys[:n] if abs(y - summ["min"]) <= tol)
        sat_frac = tcfg.get("saturation_tail_fraction", 0.10)
        if at_max / n >= sat_frac and at_max >= 5:
            flags.append(f"UPPER_SATURATION_CLIPPING({at_max}/{n})")
        if at_min / n >= sat_frac and at_min >= 5 and summ["min"] != 0.0:
            flags.append(f"LOWER_SATURATION_CLIPPING({at_min}/{n})")

    # Initial baseline tare drift check (first point far from zero when curve is positive)
    if span > 1e-9 and abs(ys[0]) > 0.25 * span and abs(ys[0]) > 0.25 * abs(summ["max"]):
        flags.append(f"INITIAL_BASELINE_OFFSET(y0={round(ys[0], 4)})")

    spike_indices: List[int] = []
    if n >= 8:
        diffs = [abs(ys[i] - ys[i - 1]) for i in range(1, n)]
        ds = robust_summary(diffs)
        if ds["mad"] > 1e-12:
            mult = tcfg.get("spike_diff_mad_multiplier", 8.0)
            thr = ds["median"] + mult * (ds["mad"] / 0.67448975)
            for i, dval in enumerate(diffs, 1):
                if dval > thr and dval > 0.15 * max(1e-9, span):
                    spike_indices.append(i)
            if spike_indices:
                flags.append(f"ABRUPT_SPIKE_OR_FRACTURE_DROP(count={len(spike_indices)})")

    # Trapezoidal AUC & initial stiffness slope (10%-40% of peak_y on rising flank)
    auc = 0.0
    for i in range(1, n):
        auc += 0.5 * (ys[i] + ys[i - 1]) * (xs[i] - xs[i - 1])
    peak_idx = ys[:n].index(summ["max"])

    initial_slope: Optional[float] = None
    if peak_idx >= 3 and span > 1e-12:
        lo_y = summ["min"] + 0.10 * span
        hi_y = summ["min"] + 0.45 * span
        lin_x, lin_y = [], []
        for i in range(peak_idx + 1):
            if lo_y <= ys[i] <= hi_y:
                lin_x.append(xs[i])
                lin_y.append(ys[i])
        if len(lin_x) >= 3:
            tr_lin = ols_trend(lin_x, lin_y)
            initial_slope = tr_lin.get("slope")

    # Post-peak drop ratio (brittle drop vs retained plateau)
    post_peak_drop_ratio: Optional[float] = None
    if peak_idx < n - 1 and abs(summ["max"]) > 1e-12:
        min_after = min(ys[peak_idx + 1:n])
        post_peak_drop_ratio = round((summ["max"] - min_after) / max(1e-12, abs(summ["max"])), 4)

    return {
        "n_points": n,
        "x_min": round(min(xs[:n]), 6),
        "x_max": round(max(xs[:n]), 6),
        "y_min": summ["min"],
        "y_max": summ["max"],
        "y_median": summ["median"],
        "y_mean": summ["mean"],
        "y_sd": summ["sd"],
        "peak_x": round(xs[peak_idx], 6),
        "peak_y": summ["max"],
        "auc_trapz": round(auc, 6),
        "initial_slope": initial_slope,
        "post_peak_drop_ratio": post_peak_drop_ratio,
        "spike_indices": spike_indices[:10],
        "shape_flags": flags,
    }


def compute_paired_comparison(
    split_pairs: List[Tuple[str, float, float]],
    label_a: str,
    label_b: str,
) -> Dict[str, Any]:
    """Compute paired split-by-split comparison between two estimators/conditions."""
    n = len(split_pairs)
    if n < 2:
        return {"n_splits": n, "valid": False}
    diffs = [a - b for _, a, b in split_pairs]
    ds = robust_summary(diffs)
    a_wins = sum(1 for d in diffs if d > 1e-12)
    b_wins = sum(1 for d in diffs if d < -1e-12)
    ties = n - a_wins - b_wins
    mean_d = ds["mean"]
    sd_d = ds["sd"]
    se_d = sd_d / math.sqrt(n) if n > 0 else 0.0
    t_stat = (mean_d / se_d) if se_d > 1e-12 else (999.0 if abs(mean_d) > 1e-12 else 0.0)
    p_val = two_tailed_t_p(t_stat, n - 1) if se_d > 1e-12 else (0.0 if abs(mean_d) > 1e-12 else 1.0)

    # Check if any individual split is an outlier relative to paired differences
    split_details = []
    outlier_splits = []
    for sp, va, vb in split_pairs:
        d = va - vb
        mz = modified_z(d, ds["median"], ds["mad"])
        is_out = (mz is not None and abs(mz) >= 3.5)
        rec = {
            "split": sp,
            label_a: round(va, 6),
            label_b: round(vb, 6),
            "diff_a_minus_b": round(d, 6),
            "diff_mod_z": round(mz, 4) if mz is not None else None,
            "is_split_outlier": is_out,
        }
        split_details.append(rec)
        if is_out:
            outlier_splits.append(rec)

    return {
        "valid": True,
        "label_a": label_a,
        "label_b": label_b,
        "n_splits": n,
        "a_summary": robust_summary([a for _, a, _ in split_pairs]),
        "b_summary": robust_summary([b for _, _, b in split_pairs]),
        "paired_diff_summary": ds,
        "wins_a": a_wins,
        "wins_b": b_wins,
        "ties": ties,
        "sign_consistency_pct": round(100.0 * max(a_wins, b_wins) / n, 2),
        "paired_t": round(t_stat, 4),
        "paired_df": n - 1,
        "paired_p_two_tailed": round(p_val, 6),
        "outlier_splits": outlier_splits,
        "per_split": split_details,
    }


# ---------------------------------------------------------------------------
# Multi-Format Loaders: Adaptive Preamble Traces, Multi-Header XLSX/XLS, MATLAB
# ---------------------------------------------------------------------------

def sniff_file(path: pathlib.Path) -> Dict[str, Any]:
    ext = path.suffix.lower()
    out: Dict[str, Any] = {
        "ext": ext, "detected_type": "unknown", "size_bytes": 0,
        "readable": False, "error_code": None, "error_detail": None,
    }
    try:
        st = path.lstat()
    except OSError as exc:
        out["error_code"] = "ERR_STAT_FAILED"
        out["error_detail"] = str(exc)
        return out
    if path.is_symlink() and not path.exists():
        out["detected_type"] = "broken_symlink"
        out["error_code"] = "ERR_BROKEN_SYMLINK"
        out["error_detail"] = "Broken symlink"
        return out
    out["size_bytes"] = st.st_size
    if st.st_size == 0:
        out["detected_type"] = "empty"
        out["readable"] = True
        out["error_code"] = "WARN_EMPTY_FILE"
        out["error_detail"] = "Zero-byte file"
        return out
    try:
        with path.open("rb") as f:
            head = f.read(4096)
    except PermissionError as exc:
        out["error_code"] = "ERR_PERMISSION_DENIED"
        out["error_detail"] = str(exc)
        return out
    except OSError as exc:
        out["error_code"] = "ERR_READ_FAILED"
        out["error_detail"] = str(exc)
        return out

    out["readable"] = True
    stripped = head.lstrip()
    if head.startswith(b"%PDF-"):
        out["detected_type"] = "pdf"
    elif head.startswith(b"PK\x03\x04"):
        out["detected_type"] = ext.lstrip(".") if ext in (".xlsx", ".docx", ".pptx") else "zip"
    elif head.startswith(b"\xd0\xcf\x11\xe0") or ext == ".xls":
        out["detected_type"] = "xls"
    elif ext == ".mat" or head.startswith(b"MATLAB "):
        out["detected_type"] = "mat"
    elif stripped.lower().startswith((b"<!doctype html", b"<html")):
        out["detected_type"] = "html"
        if ext in (".pdf", ".csv", ".xlsx", ".xls"):
            out["error_code"] = "ERR_DISGUISED_EXTENSION"
            out["error_detail"] = f"HTML content disguised as {ext}"
    elif ext == ".json" and stripped.startswith((b"{", b"[")):
        out["detected_type"] = "json"
    elif ext in (".csv", ".tsv", ".dat"):
        out["detected_type"] = ext.lstrip(".")
    elif ext == ".m":
        out["detected_type"] = "matlab_script"
    elif b"\x00" in head[:512]:
        out["detected_type"] = "binary"
    else:
        out["detected_type"] = "text"

    if ext == ".pdf" and out["detected_type"] != "pdf" and not out["error_code"]:
        out["error_code"] = "ERR_CORRUPT_OR_DISGUISED_PDF"
        out["error_detail"] = f"Extension .pdf but detected {out['detected_type']}"
    return out


def _split_line_cells(line: str, delim: Optional[str]) -> List[str]:
    if delim in (",", "\t", ";"):
        return next(csv.reader([line], delimiter=delim))
    return re.split(r"\s+", line.strip())


def _detect_delimiter_for_lines(lines: List[str]) -> Optional[str]:
    tail = [ln for ln in lines[-min(12, len(lines)):] if ln.strip()]
    if not tail:
        return None
    for d in ("\t", ",", ";"):
        counts = [ln.count(d) for ln in tail]
        hits = sum(1 for c in counts if c >= 1)
        if hits >= max(2, int(0.6 * len(tail))):
            return d
    return None


def parse_delimited_with_preamble(path: pathlib.Path, max_rows: int = 12000) -> Dict[str, Any]:
    """Parse delimited text/CSV/TSV/DAT/TXT cleanly even with 1..50 lines of instrument preamble."""
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        all_lines = text.splitlines()
        non_empty = [(i + 1, ln) for i, ln in enumerate(all_lines) if ln.strip()]
        if not non_empty:
            return {"ok": False, "error": "WARN_EMPTY_TABLE", "preamble": {}, "headers": [], "rows": [], "data_start_line": 1, "is_trace": False}

        delim = _detect_delimiter_for_lines([ln for _, ln in non_empty[:80]])
        parsed_rows = [(lno, _split_line_cells(ln, delim)) for lno, ln in non_empty[:max_rows]]

        # Find start of first contiguous numeric block (>=4 consecutive rows with >=2 numeric cols & consistent width)
        numeric_start_idx: Optional[int] = None
        scan_lim = min(len(parsed_rows), 70)
        for i in range(scan_lim):
            row_i = [c.strip() for c in parsed_rows[i][1] if c.strip() != ""]
            if len(row_i) < 2:
                continue
            # Check if >=4 consecutive rows from i have >=2 numeric values and >=75% numeric cells
            consec_ok = True
            for k in range(i, min(i + 4, len(parsed_rows))):
                rk = [c.strip() for c in parsed_rows[k][1]]
                n_num = sum(1 for c in rk if parse_float(c) is not None)
                n_non = sum(1 for c in rk if c != "")
                if n_num < 2 or n_non == 0 or (n_num / n_non) < 0.70:
                    consec_ok = False
                    break
            if consec_ok and (len(parsed_rows) - i) >= 4:
                numeric_start_idx = i
                break

        # Extract preamble key:value metadata above numeric/table start
        preamble_kv: Dict[str, str] = {}
        preamble_lines: List[str] = []
        if numeric_start_idx is not None and numeric_start_idx > 0:
            for lno, cells in parsed_rows[:numeric_start_idx]:
                joined = " ".join(c.strip() for c in cells if c.strip())
                preamble_lines.append(joined)
                m = re.match(r"^([A-Za-z0-9_\-\s/().#]{2,36})\s*[:=]\s*(.+)$", joined)
                if m:
                    preamble_kv[m.group(1).strip()] = m.group(2).strip()
                elif len(cells) == 2 and cells[0].strip() and cells[1].strip() and parse_float(cells[0]) is None:
                    preamble_kv[cells[0].strip().rstrip(":")] = cells[1].strip()

        # Decide whether this is a raw trace (2..6 numeric columns, >=12 numeric rows, no grouping header)
        if numeric_start_idx is not None:
            data_slice = [cells for _, cells in parsed_rows[numeric_start_idx:]]
            ncols = len(data_slice[0])
            hdr_row: List[str] = []
            unit_row: List[str] = []
            if numeric_start_idx >= 1:
                cand1 = [c.strip() for c in parsed_rows[numeric_start_idx - 1][1]]
                if len(cand1) == ncols:
                    # Could cand1 be a units row like (mm), (N), s and cand2 be the real column names?
                    if numeric_start_idx >= 2 and len(parsed_rows[numeric_start_idx - 2][1]) == ncols:
                        cand2 = [c.strip() for c in parsed_rows[numeric_start_idx - 2][1]]
                        if all(len(c) <= 18 for c in cand1) and any(re.search(r"(mm|cm|m|n|kn|mpa|kpa|s|ms|min|h|c|k|%|v|mv|a|ma|\(.*\)|\[.*\])", c.lower()) for c in cand1):
                            hdr_row = cand2
                            unit_row = cand1
                        else:
                            hdr_row = cand1
                    else:
                        hdr_row = cand1

            merged_headers = []
            for ci in range(ncols):
                h = hdr_row[ci] if ci < len(hdr_row) and hdr_row[ci] else f"col_{ci+1}"
                u = unit_row[ci] if ci < len(unit_row) and unit_row[ci] else ""
                merged_headers.append(f"{h} ({u.strip('()[] ')})" if (u and u.strip("()[] ") not in h) else h)

            hdr_low = " ".join(merged_headers).lower()
            has_group_hdr = any(k in hdr_low for k in ("batch", "group", "estimator", "split", "arm", "treatment", "sample_id", "replicate", "control", "model"))
            sample_check = data_slice[:min(40, len(data_slice))]
            num_ratio = sum(1 for r in sample_check for c in r[:ncols] if parse_float(c) is not None) / max(1, len(sample_check) * ncols)
            is_trace = (len(data_slice) >= 12) and (2 <= ncols <= 6) and (num_ratio >= 0.85) and (not has_group_hdr)

            return {
                "ok": True,
                "error": None,
                "preamble": preamble_kv,
                "preamble_lines_count": numeric_start_idx,
                "headers": merged_headers,
                "rows": [merged_headers] + data_slice,
                "data_start_line": parsed_rows[numeric_start_idx][0],
                "is_trace": is_trace,
            }

        # Standard tabular file (e.g., mixed string + numeric columns like Iris 5-split or sample sheet)
        raw_rows = [[c.strip() for c in cells] for _, cells in parsed_rows]
        return {
            "ok": True,
            "error": None,
            "preamble": preamble_kv,
            "preamble_lines_count": 0,
            "headers": raw_rows[0] if raw_rows else [],
            "rows": raw_rows,
            "data_start_line": parsed_rows[0][0],
            "is_trace": False,
        }
    except Exception as exc:
        return {"ok": False, "error": f"ERR_DELIMITED_PARSE:{exc}", "preamble": {}, "headers": [], "rows": [], "data_start_line": 1, "is_trace": False}


def detect_table_header_row(rows: List[List[str]], max_scan: int = 15) -> Tuple[int, List[str], List[List[str]]]:
    """Auto-locate the true column header row in multi-header scientific Excel/CSV sheets,
    optionally merging a unit sub-header row immediately beneath it."""
    if not rows:
        return 0, [], []
    if len(rows) == 1:
        return 0, [c.strip() or f"col_{i+1}" for i, c in enumerate(rows[0])], []

    scan_lim = min(len(rows) - 1, max_scan)
    best_idx = 0
    best_score = -1.0

    for i in range(scan_lim):
        r = [c.strip() for c in rows[i]]
        non_empty = [c for c in r if c != ""]
        if len(non_empty) < 2:
            continue
        str_cnt = sum(1 for c in non_empty if parse_float(c) is None)
        if str_cnt < max(2, int(0.6 * len(non_empty))):
            continue
        # Score by how well subsequent 1..5 rows look like structured data matching width
        next_rows = rows[i + 1: min(len(rows), i + 7)]
        if not next_rows:
            continue
        # Skip potential unit sub-row when checking numeric body
        body_check = next_rows[1:] if (len(next_rows) >= 2 and sum(1 for c in next_rows[0] if parse_float(c) is not None) == 0) else next_rows
        if not body_check:
            body_check = next_rows
        num_in_body = sum(1 for br in body_check for c in br if parse_float(c) is not None)
        width_match = sum(1 for br in body_check if sum(1 for c in br if c.strip()) >= max(2, len(non_empty) - 2))
        score = len(non_empty) * 2.0 + str_cnt * 1.5 + (num_in_body / max(1, len(body_check))) * 2.0 + width_match * 1.0 - i * 0.25
        if score > best_score:
            best_score = score
            best_idx = i

    raw_hdr = [c.strip() for c in rows[best_idx]]
    data_start = best_idx + 1

    # Check if immediate next row is a pure units sub-header row
    unit_row: List[str] = []
    if data_start < len(rows):
        nxt = [c.strip() for c in rows[data_start]]
        nxt_non = [c for c in nxt if c != ""]
        nxt_num = sum(1 for c in nxt_non if parse_float(c) is not None)
        if nxt_non and nxt_num == 0 and any(re.search(r"(mg|ug|µg|ng|ml|ul|µl|mm|cm|kn|mpa|kpa|%|min|hr|h|day|°c|c|k|mol|nm|rpm|hz|s\b|n\b|unit)", c.lower()) for c in nxt_non):
            unit_row = nxt
            data_start += 1

    width = max(len(raw_hdr), max((len(r) for r in rows[data_start:data_start + 50]), default=len(raw_hdr)))
    headers: List[str] = []
    seen: Dict[str, int] = {}
    for ci in range(width):
        h = raw_hdr[ci] if ci < len(raw_hdr) and raw_hdr[ci] else f"col_{ci+1}"
        u = unit_row[ci] if ci < len(unit_row) and unit_row[ci] else ""
        if u and u.strip("()[] ") not in h:
            h = f"{h} ({u.strip('()[] ')})"
        cnt = seen.get(h, 0)
        seen[h] = cnt + 1
        headers.append(f"{h}_{cnt+1}" if cnt > 0 else h)

    return best_idx, headers, rows[data_start:]


def _col_ref_to_idx(ref: str) -> int:
    m = re.match(r"^([A-Za-z]+)", ref)
    if not m:
        return 0
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def extract_excel_sheets(path: pathlib.Path, max_rows_per_sheet: int = 8000) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Extract all sheets from .xlsx or legacy .xls."""
    ext = path.suffix.lower()
    if ext == ".xls":
        try:
            import pandas as pd  # type: ignore
            xl = pd.ExcelFile(str(path))
            sheets = []
            for sn in xl.sheet_names:
                df = xl.parse(sn, header=None)
                rows = [[("" if (v is None or (isinstance(v, float) and math.isnan(v))) else str(v)) for v in row] for row in df.values.tolist()[:max_rows_per_sheet]]
                rows = [r for r in rows if any(c.strip() for c in r)]
                sheets.append({"sheet": str(sn), "rows": rows})
            return sheets, None
        except Exception:
            pass
        try:
            import xlrd  # type: ignore
            wb = xlrd.open_workbook(str(path))
            sheets = []
            for sh in wb.sheets():
                rows = []
                for r_i in range(min(sh.nrows, max_rows_per_sheet)):
                    vals = [str(sh.cell_value(r_i, c_i)) for c_i in range(sh.ncols)]
                    if any(v.strip() for v in vals):
                        rows.append(vals)
                sheets.append({"sheet": sh.name, "rows": rows})
            return sheets, None
        except Exception as exc:
            return [], f"ERR_XLS_PARSER_UNAVAILABLE:{exc}"

    try:
        import openpyxl  # type: ignore
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        sheets = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            rows = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                if r_idx >= max_rows_per_sheet:
                    break
                vals = ["" if v is None else str(v) for v in row]
                if any(v.strip() for v in vals):
                    rows.append(vals)
            sheets.append({"sheet": sname, "rows": rows})
        wb.close()
        return sheets, None
    except Exception:
        pass

    # Pure-stdlib OOXML reader with real workbook sheet names + sparse cell alignment
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            shared: List[str] = []
            if "xl/sharedStrings.xml" in names:
                sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in sroot.iter():
                    if si.tag.endswith("}si"):
                        shared.append("".join(n.text or "" for n in si.iter() if n.tag.endswith("}t")))

            sheet_entries: List[Tuple[str, str]] = []
            if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
                rels_map: Dict[str, str] = {}
                rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rroot.iter():
                    if rel.tag.endswith("}Relationship"):
                        rid = rel.attrib.get("Id", "")
                        tgt = rel.attrib.get("Target", "").lstrip("/")
                        if not tgt.startswith("xl/"):
                            tgt = "xl/" + tgt
                        rels_map[rid] = tgt
                wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wroot.iter():
                    if sh.tag.endswith("}sheet"):
                        sname = sh.attrib.get("name", "Sheet")
                        rid = next((v for k, v in sh.attrib.items() if k.endswith("}id") or k == "r:id"), "")
                        if rid in rels_map and rels_map[rid] in names:
                            sheet_entries.append((sname, rels_map[rid]))

            if not sheet_entries:
                for sn in sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
                    sheet_entries.append((pathlib.Path(sn).stem, sn))

            sheets = []
            for sname, spath in sheet_entries:
                sroot = ET.fromstring(zf.read(spath))
                rows = []
                for row in sroot.iter():
                    if not row.tag.endswith("}row"):
                        continue
                    if len(rows) >= max_rows_per_sheet:
                        break
                    cell_map: Dict[int, str] = {}
                    max_col = -1
                    for c in list(row):
                        if not c.tag.endswith("}c"):
                            continue
                        cref = c.attrib.get("r", "")
                        cidx = _col_ref_to_idx(cref) if cref else (max_col + 1)
                        max_col = max(max_col, cidx)
                        ct = c.attrib.get("t", "")
                        ve = next((ch for ch in list(c) if ch.tag.endswith("}v")), None)
                        ie = next((ch for ch in list(c) if ch.tag.endswith("}is")), None)
                        v = ""
                        if ct == "s" and ve is not None and (ve.text or "").isdigit():
                            ii = int(ve.text)
                            v = shared[ii] if ii < len(shared) else ""
                        elif ct == "inlineStr" and ie is not None:
                            v = "".join(n.text or "" for n in ie.iter() if n.tag.endswith("}t"))
                        elif ve is not None and ve.text is not None:
                            v = ve.text
                        cell_map[cidx] = v
                    if max_col >= 0:
                        vals = [cell_map.get(i, "") for i in range(max_col + 1)]
                        if any(x.strip() for x in vals):
                            rows.append(vals)
                sheets.append({"sheet": sname, "rows": rows})
            return sheets, None
    except Exception as exc:
        return [], f"ERR_XLSX_PARSE:{exc}"


def summarize_matlab_script(path: pathlib.Path, rel_path: str) -> Dict[str, Any]:
    """Extract function headers, constants/thresholds, file references, and key formulas from .m script."""
    txt = path.read_text(encoding="utf-8", errors="replace")
    lines = txt.splitlines()
    funcs = [ln.strip() for ln in lines if re.match(r"^\s*function\b", ln)]
    file_refs = sorted(set(re.findall(r"['\"]([^'\"]+\.(?:csv|txt|dat|xlsx|xls|mat|tsv))['\"]", txt, re.IGNORECASE)))
    assignments = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith("%"):
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=\s*[^=]", s) and len(s) <= 140:
            assignments.append(f"line:{idx}: {s}")
    return {
        "source_file": rel_path,
        "line_count": len(lines),
        "functions": funcs[:10],
        "referenced_files": file_refs[:20],
        "key_assignments_and_formulas": assignments[:30],
    }


def extract_pdf_text(path: pathlib.Path) -> Tuple[str, str, Optional[str]]:
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        txt = "\n\n".join(f"--- Page {i} ---\n{p.get_text('text') or ''}" for i, p in enumerate(doc, 1))
        doc.close()
        return txt, "fitz", (None if len(txt.strip()) >= 20 else "ERR_SCANNED_NO_TEXT")
    except Exception:
        pass
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            return "", "pypdf", "ERR_PDF_ENCRYPTED"
        txt = "\n\n".join(f"--- Page {i} ---\n{p.extract_text() or ''}" for i, p in enumerate(reader.pages, 1))
        return txt, "pypdf", (None if len(txt.strip()) >= 20 else "ERR_SCANNED_NO_TEXT")
    except Exception:
        pass
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=60)
            if proc.returncode == 0:
                return proc.stdout, "pdftotext", (None if len(proc.stdout.strip()) >= 20 else "ERR_SCANNED_NO_TEXT")
        except Exception:
            pass
    return "", "none", "ERR_PDF_TOOL_UNAVAILABLE"


def parse_case_and_contract(input_dir: pathlib.Path) -> Dict[str, Any]:
    cj_p = input_dir / "case.json"
    tm_p = input_dir / "task.md"
    case_data: Dict[str, Any] = {}
    task_text = ""
    if cj_p.is_file():
        try:
            case_data = json.loads(cj_p.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            case_data = {"_parse_error": str(exc)}
    if tm_p.is_file():
        task_text = tm_p.read_text(encoding="utf-8", errors="replace")

    case_id = case_data.get("case_id") or case_data.get("id") or case_data.get("task_id") or input_dir.name or "unknown_case"
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    req_fields: List[str] = []
    if isinstance(contract_raw, dict):
        for lk in ("required_fields", "required"):
            if isinstance(contract_raw.get(lk), list):
                req_fields.extend(str(x) for x in contract_raw[lk])
        for dk in ("fields", "properties"):
            v = contract_raw.get(dk)
            if isinstance(v, dict):
                req_fields.extend(str(k) for k in v.keys())
            elif isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        req_fields.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        req_fields.append(str(item["name"]))
        meta = {"required_fields", "required", "fields", "properties", "format", "type", "description", "files", "artifacts", "required_files", "expected_files"}
        for k in contract_raw.keys():
            if k not in meta:
                req_fields.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            if isinstance(item, str):
                req_fields.append(item)
            elif isinstance(item, dict) and item.get("name"):
                req_fields.append(str(item["name"]))
    return {
        "case_id": str(case_id),
        "case_json": case_data,
        "task_md_text": task_text,
        "output_contract_fields": list(dict.fromkeys(req_fields)),
    }


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def append_jsonl(path: pathlib.Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
