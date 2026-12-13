#!/usr/bin/env python3
"""Deterministic Decimal arithmetic & unit-conversion helper for Stage 2 semantic audit.

Eliminates LLM mental math errors when verifying prose-only budgets, sample conservation,
unit conversions, booking overlaps, or finite parameter-domain bounds.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
import json
import pathlib
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from audit_common import convert_unit, fmt_decimal, to_decimal


def cmd_convert(args: argparse.Namespace) -> Dict[str, Any]:
    v = to_decimal(args.value)
    if v is None:
        return {"ok": False, "error": f"Invalid numeric value: {args.value}"}
    res = convert_unit(v, args.from_unit, args.to_unit)
    if res.get("ok"):
        res["value"] = fmt_decimal(res["value"])
    return res


def cmd_budget(args: argparse.Namespace) -> Dict[str, Any]:
    items = json.loads(args.items_json)
    total = Decimal("0")
    lines: List[Dict[str, Any]] = []
    for it in items:
        qty = to_decimal(it.get("qty", 1))
        price = to_decimal(it.get("unit_price", 0))
        if qty is None or price is None:
            return {"ok": False, "error": f"Invalid qty/price in {it}"}
        sub = qty * price
        total += sub
        lines.append({
            "name": it.get("name", "item"),
            "formula": f"{fmt_decimal(qty)} * {fmt_decimal(price)} = {fmt_decimal(sub)}",
            "subtotal": fmt_decimal(sub),
        })
    cap = to_decimal(args.cap) if args.cap is not None else None
    out: Dict[str, Any] = {"ok": True, "lines": lines, "total": fmt_decimal(total)}
    if cap is not None:
        diff = cap - total
        out["cap"] = fmt_decimal(cap)
        out["surplus_or_deficit"] = fmt_decimal(diff)
        out["within_cap"] = diff >= Decimal("0")
    return out


def cmd_samples(args: argparse.Namespace) -> Dict[str, Any]:
    g = to_decimal(args.groups) or Decimal("1")
    c = to_decimal(args.conditions) or Decimal("1")
    r = to_decimal(args.replicates) or Decimal("1")
    t = to_decimal(args.timepoints) or Decimal("1")
    u = to_decimal(args.per_sample) or Decimal("1")
    att = to_decimal(args.attrition) or Decimal("0")
    if att > Decimal("1"):
        att = att / Decimal("100")
    base = g * c * r * t * u
    req = base * (Decimal("1") + att)
    avail = to_decimal(args.available) if args.available is not None else None
    out: Dict[str, Any] = {
        "ok": True,
        "base_required": fmt_decimal(base),
        "required_with_attrition": fmt_decimal(req),
        "formula": f"{fmt_decimal(g)}*{fmt_decimal(c)}*{fmt_decimal(r)}*{fmt_decimal(t)}*{fmt_decimal(u)}*(1+{fmt_decimal(att)}) = {fmt_decimal(req)}",
    }
    if avail is not None:
        out["available"] = fmt_decimal(avail)
        out["surplus_or_deficit"] = fmt_decimal(avail - req)
        out["sufficient"] = avail >= req
    return out


def cmd_domain(args: argparse.Namespace) -> Dict[str, Any]:
    v = to_decimal(args.value)
    lo = to_decimal(args.min) if args.min is not None else None
    hi = to_decimal(args.max) if args.max is not None else None
    if v is None:
        return {"ok": False, "error": "Invalid value"}
    cmp_v = v
    note = ""
    if args.unit and args.domain_unit and args.unit.lower() != args.domain_unit.lower():
        conv = convert_unit(v, args.unit, args.domain_unit)
        if not conv.get("ok"):
            return conv
        cmp_v = conv["value"]
        note = conv["formula"]
    in_bounds = True
    if lo is not None and cmp_v < lo:
        in_bounds = False
    if hi is not None and cmp_v > hi:
        in_bounds = False
    return {
        "ok": True,
        "converted_value": fmt_decimal(cmp_v),
        "conversion": note,
        "min": fmt_decimal(lo) if lo is not None else None,
        "max": fmt_decimal(hi) if hi is not None else None,
        "in_domain": in_bounds,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic Decimal scientific feasibility calculator.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_conv = sub.add_parser("convert", help="Unit conversion")
    p_conv.add_argument("value")
    p_conv.add_argument("from_unit")
    p_conv.add_argument("to_unit")

    p_bud = sub.add_parser("budget", help="Exact budget sum & cap check")
    p_bud.add_argument("--items-json", required=True, help='JSON array of {"name","qty","unit_price"}')
    p_bud.add_argument("--cap", default=None)

    p_smp = sub.add_parser("samples", help="Exact sample conservation calculation")
    p_smp.add_argument("--groups", default="1")
    p_smp.add_argument("--conditions", default="1")
    p_smp.add_argument("--replicates", default="1")
    p_smp.add_argument("--timepoints", default="1")
    p_smp.add_argument("--per-sample", default="1")
    p_smp.add_argument("--attrition", default="0")
    p_smp.add_argument("--available", default=None)

    p_dom = sub.add_parser("domain", help="Unit-aware parameter domain check")
    p_dom.add_argument("--value", required=True)
    p_dom.add_argument("--unit", default="")
    p_dom.add_argument("--min", default=None)
    p_dom.add_argument("--max", default=None)
    p_dom.add_argument("--domain-unit", default="")

    args = ap.parse_args()
    dispatch = {
        "convert": cmd_convert,
        "budget": cmd_budget,
        "samples": cmd_samples,
        "domain": cmd_domain,
    }
    res = dispatch[args.cmd](args)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
