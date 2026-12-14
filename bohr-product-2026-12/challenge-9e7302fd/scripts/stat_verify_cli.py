#!/usr/bin/env python3
"""Batchable Deterministic Statistical Calculator, Evidence Lookup & Optional Companion Renderer (v3.0)."""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import re
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from stat_math import (
    adjust_pvalues,
    approx_two_sample_n,
    evaluate_2x2_table,
    evaluate_ci_consistency,
    evaluate_grim,
    evaluate_percentage_consistency,
    evaluate_statcheck,
    evaluate_two_sample_t,
)


def _run_one_batch_item(item: Dict[str, Any]) -> Dict[str, Any]:
    op = str(item.get("op") or item.get("cmd") or "").lower().strip()
    label = item.get("id") or item.get("label")
    try:
        if op == "statcheck":
            res = evaluate_statcheck(
                str(item["type"]), str(item["stat"]), str(item.get("p_op", item.get("op_p", "="))),
                str(item["p"]), df1=item.get("df1"), df2=item.get("df2"),
                alpha=float(item.get("alpha", 0.05)), tailed=str(item.get("tailed", "two")),
            )
        elif op == "ci":
            res = evaluate_ci_consistency(
                float(item["est"]), float(item["low"]), float(item["high"]),
                scale=str(item.get("scale", "linear")),
                p_value=float(item["p"]) if item.get("p") is not None else None,
                p_op=str(item.get("p_op", "=")),
                alpha=float(item.get("alpha", 0.05)),
                p_binding_confidence=str(item.get("p_binding_confidence", "direct")),
            )
        elif op == "pct":
            res = evaluate_percentage_consistency(int(item["k"]), int(item["n"]), str(item["reported"]))
        elif op == "two-sample-t":
            res = evaluate_two_sample_t(
                float(item["m1"]), float(item["sd1"]), int(item["n1"]),
                float(item["m2"]), float(item["sd2"]), int(item["n2"]),
            )
        elif op == "two-by-two":
            res = evaluate_2x2_table(int(item["a"]), int(item["b"]), int(item["c"]), int(item["d"]))
        elif op == "grim":
            res = evaluate_grim(str(item["mean"]), int(item["n"]))
        elif op == "adjust":
            pvals = [float(x) for x in item["pvals"]]
            meth = str(item.get("method", "bh"))
            res = {"method": meth, "raw": pvals, "adjusted": adjust_pvalues(pvals, method=meth)}
        elif op == "power-n":
            res = approx_two_sample_n(
                float(item["d"]), alpha=float(item.get("alpha", 0.05)),
                power=float(item.get("power", 0.80)), two_tailed=bool(item.get("two_tailed", True)),
            )
        else:
            res = {"ok": False, "error": f"Unknown batch op: {op!r}"}
    except Exception as exc:
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if label is not None:
        res = {"id": label, **res}
    return res


def _query_evidence(work_dir: pathlib.Path, ev_id: str | None, search: str | None, file_filter: str | None, limit: int) -> Dict[str, Any]:
    ev_path = work_dir / "evidence_index.jsonl"
    if not ev_path.is_file():
        return {"ok": False, "error": f"Missing {ev_path}; run inspect_and_index.py first."}
    cards: List[Dict[str, Any]] = []
    for line in ev_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        card = json.loads(line)
        if ev_id and card.get("evidence_id") != ev_id:
            continue
        if file_filter and file_filter.lower() not in str(card.get("source_file", "")).lower():
            continue
        if search and not re.search(search, str(card.get("text", "")), re.IGNORECASE):
            continue
        cards.append(card)
        if len(cards) >= limit:
            break
    return {"ok": True, "matched_count": len(cards), "cards": cards}


def _render_companion_report(result_path: pathlib.Path, output_dir: pathlib.Path) -> Dict[str, Any]:
    """Optional read-only helper rendering review_report.md & review_checklist.csv from a finalized result.json."""
    res = json.loads(result_path.read_text(encoding="utf-8"))
    cid = res.get("case_id", "unknown")
    findings = res.get("findings") if isinstance(res.get("findings"), list) else []

    md_lines: List[str] = [
        f"# Research Methods & Statistical Review Report — `{cid}`",
        "",
        f"- **Status**: `{res.get('status', 'unknown')}`",
    ]
    if isinstance(res.get("summary"), str) and res["summary"].strip():
        md_lines.extend(["", "## Executive Summary", res["summary"].strip()])
    elif isinstance(res.get("executive_summary"), str) and res["executive_summary"].strip():
        md_lines.extend(["", "## Executive Summary", res["executive_summary"].strip()])

    if isinstance(res.get("facet_assessments"), list) and res["facet_assessments"]:
        md_lines.extend(["", "## Facet Assessments", "", "| Facet | Status | Summary |", "|---|---|---|"])
        for fa in res["facet_assessments"]:
            if isinstance(fa, dict):
                md_lines.append(
                    f"| `{fa.get('facet', '')}` | `{fa.get('status', '')}` | {str(fa.get('summary', '')).replace('|', '/')} |"
                )

    if findings:
        md_lines.extend([
            "", "## Itemized Findings", "",
            "| ID | Facet | Type | Severity | Location | Finding & Revision |",
            "|---|---|---|---|---|---|",
        ])
        for idx, fd in enumerate(findings, 1):
            if not isinstance(fd, dict):
                continue
            evs = fd.get("evidence") or []
            loc = "; ".join(
                f"`{e.get('source_file', '')}@{e.get('locator', '')}`"
                for e in evs if isinstance(e, dict)
            ) or "*(manuscript-level)*"
            md_lines.append(
                f"| `{fd.get('finding_id', f'F{idx:03d}')}` | `{fd.get('facet', '')}` | `{fd.get('finding_type', '')}` | `{fd.get('severity', '')}` | {loc} | **{str(fd.get('title', '')).replace('|', '/')}** — {str(fd.get('revision_suggestion', '')).replace('|', '/')} |"
            )

    report_p = output_dir / "review_report.md"
    report_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    csv_p = output_dir / "review_checklist.csv"
    with csv_p.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["finding_id", "facet", "finding_type", "severity", "title", "locators", "quotes", "rationale", "revision_suggestion"])
        for idx, fd in enumerate(findings, 1):
            if not isinstance(fd, dict):
                continue
            evs = fd.get("evidence") or []
            locs = "; ".join(f"{e.get('source_file', '')}@{e.get('locator', '')}" for e in evs if isinstance(e, dict))
            qs = " | ".join(str(e.get("verbatim_quote", ""))[:180] for e in evs if isinstance(e, dict))
            w.writerow([
                fd.get("finding_id", f"F{idx:03d}"), fd.get("facet", ""), fd.get("finding_type", ""),
                fd.get("severity", ""), fd.get("title", ""), locs, qs,
                fd.get("rationale", ""), fd.get("revision_suggestion", ""),
            ])

    return {"ok": True, "written": [str(report_p), str(csv_p)], "findings_rendered": len(findings)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Batchable statistical verification CLI & evidence lookup (v3.0).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sc = sub.add_parser("statcheck", help="Recompute exact p-value for t/F/chi2/z/r")
    p_sc.add_argument("--type", required=True, choices=["t", "F", "f", "chi2", "z", "r"])
    p_sc.add_argument("--stat", required=True)
    p_sc.add_argument("--df1", type=float, default=None)
    p_sc.add_argument("--df2", type=float, default=None)
    p_sc.add_argument("--op", default="=")
    p_sc.add_argument("--p", required=True)
    p_sc.add_argument("--tailed", choices=["two", "one", "auto"], default="two")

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

    p_t2 = sub.add_parser("two-sample-t", help="Scale-invariant Student & Welch t, p, Cohen's d from mean/SD/n")
    p_t2.add_argument("--m1", type=float, required=True)
    p_t2.add_argument("--sd1", type=float, required=True)
    p_t2.add_argument("--n1", type=int, required=True)
    p_t2.add_argument("--m2", type=float, required=True)
    p_t2.add_argument("--sd2", type=float, required=True)
    p_t2.add_argument("--n2", type=int, required=True)

    p_2x2 = sub.add_parser("two-by-two", help="Pearson/Yates chi2, exact Fisher p, OR & RR 95% CIs")
    p_2x2.add_argument("--a", type=int, required=True)
    p_2x2.add_argument("--b", type=int, required=True)
    p_2x2.add_argument("--c", type=int, required=True)
    p_2x2.add_argument("--d", type=int, required=True)

    p_gr = sub.add_parser("grim", help="Run GRIM test for integer-scale mean")
    p_gr.add_argument("--mean", required=True)
    p_gr.add_argument("--n", type=int, required=True)

    p_adj = sub.add_parser("adjust", help="Bonferroni / Holm / Benjamini-Hochberg FDR adjustment")
    p_adj.add_argument("--method", choices=["bonferroni", "holm", "bh"], default="bh")
    p_adj.add_argument("--pvals", required=True)

    p_pw = sub.add_parser("power-n", help="Approximate two-sample N for Cohen's d")
    p_pw.add_argument("--d", type=float, required=True)
    p_pw.add_argument("--alpha", type=float, default=0.05)
    p_pw.add_argument("--power", type=float, default=0.80)

    p_bat = sub.add_parser("batch", help="Run multiple statistical checks in 1 call via --json or --file")
    p_bat.add_argument("--json", dest="json_str", default=None)
    p_bat.add_argument("--file", dest="json_file", default=None)

    p_ev = sub.add_parser("evidence", help="Query indexed evidence cards by ID, file, or regex")
    p_ev.add_argument("--work", required=True)
    p_ev.add_argument("--id", dest="ev_id", default=None)
    p_ev.add_argument("--search", default=None)
    p_ev.add_argument("--file", dest="file_filter", default=None)
    p_ev.add_argument("--limit", type=int, default=8)

    p_ren = sub.add_parser("render-report", help="Optionally render review_report.md & review_checklist.csv (read-only on result.json)")
    p_ren.add_argument("--result", required=True)
    p_ren.add_argument("--output", required=True)

    args = ap.parse_args()
    if args.cmd == "statcheck":
        res: Any = evaluate_statcheck(args.type, args.stat, args.op, args.p, df1=args.df1, df2=args.df2, tailed=args.tailed)
    elif args.cmd == "ci":
        res = evaluate_ci_consistency(args.est, args.low, args.high, scale=args.scale, p_value=args.p, p_op=args.op)
    elif args.cmd == "pct":
        res = evaluate_percentage_consistency(args.k, args.n, args.reported)
    elif args.cmd == "two-sample-t":
        res = evaluate_two_sample_t(args.m1, args.sd1, args.n1, args.m2, args.sd2, args.n2)
    elif args.cmd == "two-by-two":
        res = evaluate_2x2_table(args.a, args.b, args.c, args.d)
    elif args.cmd == "grim":
        res = evaluate_grim(args.mean, args.n)
    elif args.cmd == "adjust":
        pvals = [float(x.strip()) for x in args.pvals.split(",") if x.strip()]
        res = {"method": args.method, "raw": pvals, "adjusted": adjust_pvalues(pvals, method=args.method)}
    elif args.cmd == "power-n":
        res = approx_two_sample_n(args.d, alpha=args.alpha, power=args.power)
    elif args.cmd == "batch":
        raw_text = pathlib.Path(args.json_file).read_text(encoding="utf-8") if args.json_file else (args.json_str or "[]")
        items = json.loads(raw_text)
        res = {"count": len(items), "results": [_run_one_batch_item(it) for it in items]}
    elif args.cmd == "evidence":
        res = _query_evidence(pathlib.Path(args.work), args.ev_id, args.search, args.file_filter, args.limit)
    else:
        res = _render_companion_report(pathlib.Path(args.result), pathlib.Path(args.output))

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
