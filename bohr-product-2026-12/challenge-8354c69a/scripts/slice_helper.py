#!/usr/bin/env python3
"""Stage 2 targeted data-slice, subgroup sensitivity, and paired-split recomputation CLI helper
for challenge-8354c69a (experiment-anomaly-attributor v2.0)."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from signal_common import (
    compute_paired_comparison,
    detect_table_header_row,
    extract_excel_sheets,
    parse_delimited_with_preamble,
    parse_float,
    robust_summary,
)


def _load_table(file_path: pathlib.Path, sheet: str) -> tuple[int, List[str], List[List[str]]]:
    if file_path.suffix.lower() in (".xlsx", ".xls"):
        sheets, err = extract_excel_sheets(file_path)
        if err:
            raise RuntimeError(err)
        raw_rows = None
        if sheet:
            for s in sheets:
                if s["sheet"] == sheet:
                    raw_rows = s["rows"]
                    break
            if raw_rows is None:
                raise RuntimeError(f"Sheet '{sheet}' not found. Available: {[s['sheet'] for s in sheets]}")
        else:
            raw_rows = sheets[0]["rows"] if sheets else []
        hdr_idx, headers, data_rows = detect_table_header_row(raw_rows)
        row_offset = len(raw_rows) - len(data_rows) + 1
        return row_offset, headers, data_rows

    parsed = parse_delimited_with_preamble(file_path)
    if not parsed["ok"]:
        raise RuntimeError(parsed.get("error") or "parse error")
    hdr_idx, headers, data_rows = detect_table_header_row(parsed["rows"])
    row_offset = len(parsed["rows"]) - len(data_rows) + 1
    return row_offset, headers, data_rows


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect subgroup summaries, paired splits & outlier sensitivity.")
    ap.add_argument("--file", required=True, help="Path to CSV/TSV/XLSX/XLS file")
    ap.add_argument("--sheet", default="", help="Sheet name for Excel")
    ap.add_argument("--metric", required=True, help="Numeric column name")
    ap.add_argument("--group-by", default="", help="Optional grouping column name")
    ap.add_argument("--pair-by", default="", help="Optional split/fold column for paired comparison across 2 groups")
    ap.add_argument("--exclude-rows", default="", help="Comma-separated 1-based row indices to exclude")
    args = ap.parse_args()

    row_offset, headers, data_rows = _load_table(pathlib.Path(args.file), args.sheet)
    if args.metric not in headers:
        print(json.dumps({"ok": False, "error": f"Metric '{args.metric}' not in {headers}"}))
        return 1
    mi = headers.index(args.metric)
    gi = headers.index(args.group_by) if (args.group_by and args.group_by in headers) else None
    pi = headers.index(args.pair_by) if (args.pair_by and args.pair_by in headers) else None
    excl = {int(x.strip()) for x in args.exclude_rows.split(",") if x.strip().isdigit()}

    all_vals: List[float] = []
    kept_vals: List[float] = []
    by_group: Dict[str, List[float]] = {}
    paired_map: Dict[str, Dict[str, float]] = {}

    for idx, r in enumerate(data_rows, row_offset):
        if mi >= len(r):
            continue
        fv = parse_float(r[mi])
        if fv is None:
            continue
        all_vals.append(fv)
        if idx not in excl:
            kept_vals.append(fv)
        if gi is not None and gi < len(r):
            gv = r[gi].strip() or "(blank)"
            by_group.setdefault(gv, []).append(fv)
            if pi is not None and pi < len(r) and r[pi].strip():
                paired_map.setdefault(r[pi].strip(), {})[gv] = fv

    out: Dict[str, Any] = {"ok": True, "metric": args.metric, "all_rows": robust_summary(all_vals)}
    if excl:
        out["excluded_rows"] = sorted(excl)
        out["without_excluded_rows"] = robust_summary(kept_vals)
    if by_group:
        out["by_group"] = {k: robust_summary(v) for k, v in sorted(by_group.items())}
    if paired_map and len(by_group) == 2:
        g2 = sorted(by_group.keys())
        pairs = [(sp, m[g2[0]], m[g2[1]]) for sp, m in sorted(paired_map.items()) if g2[0] in m and g2[1] in m]
        if len(pairs) >= 2:
            out["paired_comparison"] = compute_paired_comparison(pairs, g2[0], g2[1])
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
