#!/usr/bin/env python3
"""Interactive Stage 2 deterministic statistical verification CLI."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from stat_math import (
    adjust_pvalues,
    approx_two_sample_n,
    evaluate_ci_consistency,
    evaluate_grim,
    evaluate_percentage_consistency,
    evaluate_statcheck,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic statistical verification calculator.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sc = sub.add_parser("statcheck", help="Recompute exact p-value for t/F/chi2/z/r")
    p_sc.add_argument("--type", required=True, choices=["t", "F", "f", "chi2", "z", "r"])
    p_sc.add_argument("--stat", required=True)
    p_sc.add_argument("--df1", type=float, default=None)
    p_sc.add_argument("--df2", type=float, default=None)
    p_sc.add_argument("--op", default="=")
    p_sc.add_argument("--p", required=True)

    p_ci = sub.add_parser("ci", help="Check point-estimate & CI consistency")
    p_ci.add_argument("--est", type=float, required=True)
    p_ci.add_argument("--low", type=float, required=True)
    p_ci.add_argument("--high", type=float, required=True)
    p_ci.add_argument("--scale", choices=["linear", "ratio"], default="linear")
    p_ci.add_argument("--p", type=float, default=None)
    p_ci.add_argument("--op", default="=")

    p_pct = sub.add_parser("pct", help="Check k/N percentage consistency")
    p_pct.add_argument("--k", type=int, required=True)
    p_pct.add_argument("--n", type=int, required=True)
    p_pct.add_argument("--reported", required=True)

    p_gr = sub.add_parser("grim", help="Run GRIM test for integer-scale mean")
    p_gr.add_argument("--mean", required=True)
    p_gr.add_argument("--n", type=int, required=True)

    p_adj = sub.add_parser("adjust", help="Bonferroni / Benjamini-Hochberg FDR adjustment")
    p_adj.add_argument("--method", choices=["bonferroni", "bh"], default="bh")
    p_adj.add_argument("--pvals", required=True, help="Comma-separated p-values")

    p_pw = sub.add_parser("power-n", help="Approximate two-sample N for Cohen's d")
    p_pw.add_argument("--d", type=float, required=True)
    p_pw.add_argument("--alpha", type=float, default=0.05)
    p_pw.add_argument("--power", type=float, default=0.80)

    args = ap.parse_args()
    if args.cmd == "statcheck":
        res = evaluate_statcheck(args.type, args.stat, args.op, args.p, df1=args.df1, df2=args.df2)
    elif args.cmd == "ci":
        res = evaluate_ci_consistency(args.est, args.low, args.high, scale=args.scale, p_value=args.p, p_op=args.op)
    elif args.cmd == "pct":
        res = evaluate_percentage_consistency(args.k, args.n, args.reported)
    elif args.cmd == "grim":
        res = evaluate_grim(args.mean, args.n)
    elif args.cmd == "adjust":
        pvals = [float(x.strip()) for x in args.pvals.split(",") if x.strip()]
        res = {"method": args.method, "raw": pvals, "adjusted": adjust_pvalues(pvals, method=args.method)}
    else:
        res = approx_two_sample_n(args.d, alpha=args.alpha, power=args.power)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
