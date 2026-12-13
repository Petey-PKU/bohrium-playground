#!/usr/bin/env python3
"""Shared pure-stdlib multi-format loader (CSV/TSV/multi-sheet XLSX/JSON/PDF/MD/MATLAB)
and deterministic robust statistical & curve/trace anomaly primitives
for experiment-anomaly-attributor (challenge-8354c69a)."""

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
    for m in ("numpy", "scipy", "pandas", "openpyxl", "matplotlib", "fitz", "pypdf"):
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
    s = str(val).strip().replace(",", "")
    if not s or s.lower() in ("na", "n/a", "nan", "null", "none", "-", "--", "nd", "blq", "uloq", "lloq", "inf", "-inf"):
        return None
    try:
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Pure-Python Robust Statistics & Trend/Trace Primitives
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
    if lo == hi:
        return vals[lo]
    return vals[lo] + (pos - lo) * (vals[hi] - vals[lo])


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

    # Spearman rank correlation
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

    rx = rank_list(xs[:n])
    ry = rank_list(ys[:n])
    mrx = sum(rx) / n
    mry = sum(ry) / n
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

    # Detect peak & plateau indicator
    max_y = max(ys[:n])
    min_y = min(ys[:n])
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
    """Extract key mechanical/physical curve features & shape anomalies for a single raw trace."""
    tcfg = thresholds.get("trace_shape_thresholds", {})
    n = min(len(xs), len(ys))
    if n == 0:
        return {"n_points": 0, "shape_flags": ["EMPTY_TRACE"]}

    summ = robust_summary(ys[:n])
    flags: List[str] = []

    if summ["sd"] <= tcfg.get("flatline_std_epsilon", 1e-12) and n >= 3:
        flags.append("FLATLINE_ZERO_VARIANCE")

    # Non-monotonic x-axis check
    non_mono = sum(1 for i in range(1, n) if xs[i] < xs[i - 1])
    if non_mono > max(1, int(0.05 * n)):
        flags.append("NON_MONOTONIC_INDEPENDENT_AXIS")

    # Saturation/clipping check at max or min ceiling
    if n >= 10 and (summ["max"] - summ["min"]) > 1e-12:
        tol = 1e-9 * max(1.0, abs(summ["max"]))
        at_max = sum(1 for y in ys[:n] if abs(y - summ["max"]) <= tol)
        at_min = sum(1 for y in ys[:n] if abs(y - summ["min"]) <= tol)
        sat_frac = tcfg.get("saturation_tail_fraction", 0.10)
        if at_max / n >= sat_frac and at_max >= 5:
            flags.append(f"UPPER_SATURATION_CLIPPING({at_max}/{n})")
        if at_min / n >= sat_frac and at_min >= 5 and summ["min"] != 0.0:
            flags.append(f"LOWER_SATURATION_CLIPPING({at_min}/{n})")

    # Abrupt single-step spike detection via first-difference MAD
    spike_indices: List[int] = []
    if n >= 8:
        diffs = [abs(ys[i] - ys[i - 1]) for i in range(1, n)]
        ds = robust_summary(diffs)
        if ds["mad"] > 1e-12:
            mult = tcfg.get("spike_diff_mad_multiplier", 8.0)
            thr = ds["median"] + mult * (ds["mad"] / 0.67448975)
            for i, dval in enumerate(diffs, 1):
                if dval > thr and dval > 0.15 * max(1e-9, summ["max"] - summ["min"]):
                    spike_indices.append(i)
            if spike_indices:
                flags.append(f"ABRUPT_SPIKE_OR_FRACTURE_DROP(count={len(spike_indices)})")

    # Trapezoidal area under curve (energy / integral proxy)
    auc = 0.0
    for i in range(1, n):
        auc += 0.5 * (ys[i] + ys[i - 1]) * (xs[i] - xs[i - 1])
    peak_idx = ys[:n].index(summ["max"])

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
        "spike_indices": spike_indices[:10],
        "shape_flags": flags,
    }


# ---------------------------------------------------------------------------
# Multi-Format Read-Only File Loaders (CSV/TSV, Multi-Sheet XLSX, JSON, PDF, MAT)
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
    elif ext == ".mat" or head.startswith(b"MATLAB "):
        out["detected_type"] = "mat"
    elif ext == ".xls":
        out["detected_type"] = "xls"
    elif stripped.lower().startswith((b"<!doctype html", b"<html")):
        out["detected_type"] = "html"
        if ext in (".pdf", ".csv", ".xlsx"):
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


def _col_ref_to_idx(ref: str) -> int:
    letters = re.match(r"^([A-Za-z]+)", ref)
    if not letters:
        return 0
    idx = 0
    for ch in letters.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def extract_xlsx_sheets(path: pathlib.Path, max_rows_per_sheet: int = 5000) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Extract all sheets from .xlsx using openpyxl (preferred for named sheets & formula values)
    or pure-stdlib XML fallback."""
    try:
        import openpyxl  # type: ignore
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        sheets: List[Dict[str, Any]] = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            rows: List[List[str]] = []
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

            # Resolve real sheet names from xl/workbook.xml + _rels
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


def extract_delimited_table(path: pathlib.Path, max_rows: int = 10000) -> Tuple[List[List[str]], Optional[str]]:
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig", errors="replace")
        lines = [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not lines:
            return [], "WARN_EMPTY_TABLE"
        sample = "\n".join(lines[:20])
        if path.suffix.lower() == ".tsv" or "\t" in lines[0]:
            delim = "\t"
        elif "," in lines[0]:
            delim = ","
        elif ";" in lines[0]:
            delim = ";"
        else:
            # Whitespace-delimited numeric trace
            rows = [re.split(r"\s+", ln.strip()) for ln in lines[:max_rows]]
            return rows, None
        rows = [r for i, r in enumerate(csv.reader(io.StringIO("\n".join(lines[:max_rows])), delimiter=delim)) if any(c.strip() for c in r)]
        return rows, None
    except Exception as exc:
        return [], f"ERR_DELIMITED_PARSE:{exc}"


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
