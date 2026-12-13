#!/usr/bin/env python3
"""Stage 2 targeted data-slice, subgroup sensitivity, and recomputation CLI helper
for challenge-8354c69a (experiment-anomaly-attributor)."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from signal_common import extract_delimited_table, extract_xlsx_sheets, parse_float, robust_summary


def _load_rows(file_path: pathlib.Path, sheet: str) -> List[List[str]]:
    if file_path.suffix.lower() == ".xlsx":
        sheets, err = extract_xlsx_sheets(file_path)
        if err:
            raise RuntimeError(err)
        if sheet:
            for s in sheets:
                if s["sheet"] == sheet:
                    return s["rows"]
            raise RuntimeError(f"Sheet '{sheet}' not found. Available: {[s['sheet'] for s in sheets]}")
        return sheets[0]["rows"] if sheets else []
    rows, err = extract_delimited_table(file_path)
    if err and err.startswith("ERR_"):
        raise RuntimeError(err)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect subgroup summaries & sensitivity with/without excluded rows.")
    ap.add_argument("--file", required=True, help="Path to CSV/TSV/XLSX file")
    ap.add_argument("--sheet", default="", help="Sheet name for .xlsx")
    ap.add_argument("--metric", required=True, help="Numeric column name")
    ap.add_argument("--group-by", default="", help="Optional grouping column name")
    ap.add_argument("--exclude-rows", default="", help="Comma-separated 1-based row indices to exclude for sensitivity check")
    args = ap.parse_args()

    rows = _load_rows(pathlib.Path(args.file), args.sheet)
    if len(rows) < 2:
        print(json.dumps({"ok": False, "error": "Table has <2 rows"}))
        return 1
    headers = [h.strip() for h in rows[0]]
    if args.metric not in headers:
        print(json.dumps({"ok": False, "error": f"Metric '{args.metric}' not in {headers}"}))
        return 1
    mi = headers.index(args.metric)
    gi = headers.index(args.group_by) if (args.group_by and args.group_by in headers) else None
    excl = {int(x.strip()) for x in args.exclude_rows.split(",") if x.strip().isdigit()}

    all_vals: List[float] = []
    kept_vals: List[float] = []
    by_group: Dict[str, List[float]] = {}
    for idx, r in enumerate(rows[1:], 2):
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

    out: Dict[str, Any] = {
        "ok": True,
        "metric": args.metric,
        "all_rows": robust_summary(all_vals),
    }
    if excl:
        out["excluded_rows"] = sorted(excl)
        out["without_excluded_rows"] = robust_summary(kept_vals)
    if by_group:
        out["by_group"] = {k: robust_summary(v) for k, v in sorted(by_group.items())}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
