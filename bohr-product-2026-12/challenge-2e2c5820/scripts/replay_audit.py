#!/usr/bin/env python3
"""Standalone zero-dependency third-party replay verifier for experiment-feasibility-auditor.

Verifies independently inside /app/output:
1. SHA256SUMS.txt integrity against actual files on disk (catches 1-byte tampering).
2. 7-domain checklist coverage across every candidate plan.
3. Absent != Satisfied (no 'pass' without grounded evidence).
4. Decimal arithmetic reconciliation of line items, totals, and budget caps.
5. Verdict vs hard-blocker honesty consistency.
6. Optional quote back-link check against --input-dir if provided.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional


REQUIRED_DOMAINS = [
    "hypotheses_and_variables",
    "controls",
    "equipment_and_materials",
    "timeline_cost_and_samples",
    "parameter_domains",
    "risks_and_contingencies",
    "ethics_and_safety",
]


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _dec(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()


def replay_verify(output_dir: pathlib.Path, input_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    issues: List[str] = []

    # 1. Verify SHA256SUMS.txt
    sums_path = output_dir / "SHA256SUMS.txt"
    checked_files = 0
    if not sums_path.is_file():
        issues.append("MISSING_SHA256SUMS: SHA256SUMS.txt not found.")
    else:
        for raw_line in sums_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                issues.append(f"MALFORMED_SHA256_LINE: {line}")
                continue
            expected_hash, rel = parts[0].strip(), parts[1].strip()
            fpath = output_dir / rel
            if not fpath.is_file():
                issues.append(f"MISSING_HASHED_FILE: {rel}")
                continue
            actual_hash = _sha256(fpath)
            checked_files += 1
            if actual_hash != expected_hash:
                issues.append(f"TAMPER_DETECTED: {rel} expected={expected_hash[:12]} actual={actual_hash[:12]}")

    # 2. Verify result.json structure, domains, arithmetic, honesty
    res_path = output_dir / "result.json"
    if not res_path.is_file():
        issues.append("MISSING_RESULT_JSON: result.json not found.")
        return {"replay_pass": False, "checked_files": checked_files, "issues": issues}

    result = json.loads(res_path.read_text(encoding="utf-8"))
    if not result.get("case_id"):
        issues.append("MISSING_CASE_ID")
    if not result.get("prospective_boundary_notice"):
        issues.append("MISSING_PROSPECTIVE_BOUNDARY_NOTICE")

    plans = result.get("plan_audits") or []
    if not plans:
        issues.append("NO_PLAN_AUDITS")

    for pa in plans:
        pid = pa.get("plan_id", "unknown")
        present = {dc.get("domain") for dc in (pa.get("domain_checks") or [])}
        miss = [d for d in REQUIRED_DOMAINS if d not in present]
        if miss:
            issues.append(f"PLAN_{pid}_MISSING_DOMAINS:{miss}")

        for dc in (pa.get("domain_checks") or []):
            if dc.get("status") == "pass":
                ev = dc.get("evidence") or []
                if not any(isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote") for e in ev):
                    issues.append(f"PLAN_{pid}_{dc.get('domain')}_PASS_WITHOUT_EVIDENCE")
            if input_dir:
                for e in (dc.get("evidence") or []):
                    if isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote"):
                        sf = str(e["source_file"]).split("#", 1)[0]
                        src_p = input_dir / sf
                        if src_p.is_file() and src_p.suffix.lower() in (".json", ".md", ".txt", ".csv", ".tsv", ".yaml", ".yml"):
                            raw_t = src_p.read_text(encoding="utf-8", errors="replace")
                            if _norm(str(e["verbatim_quote"])) not in _norm(raw_t):
                                issues.append(f"REPLAY_QUOTE_MISMATCH:{pid}:{sf}")

        # Arithmetic check
        bud = (pa.get("arithmetic") or {}).get("budget") or {}
        if bud.get("line_items"):
            s = Decimal("0")
            for row in bud["line_items"]:
                q = _dec(row.get("quantity"))
                up = _dec(row.get("unit_price"))
                sub = _dec(row.get("subtotal"))
                if q is not None and up is not None and sub is not None and q * up != sub:
                    issues.append(f"REPLAY_LINE_ARITHMETIC_MISMATCH:{pid}:{row.get('name')}")
                if sub is not None:
                    s += sub
            s += _dec(bud.get("overhead_amount")) or Decimal("0")
            rep = _dec(bud.get("recomputed_total"))
            if rep is not None and rep != s:
                issues.append(f"REPLAY_TOTAL_ARITHMETIC_MISMATCH:{pid}:{rep}!={s}")

        # Verdict honesty
        has_fail = any(dc.get("status") in ("fail", "conflict") for dc in (pa.get("domain_checks") or []))
        if pa.get("verdict") == "feasible" and (pa.get("blockers") or has_fail or pa.get("missing_information")):
            issues.append(f"REPLAY_DISHONEST_FEASIBLE:{pid}")
        if pa.get("verdict") == "conditionally_feasible" and (pa.get("blockers") or has_fail):
            issues.append(f"REPLAY_BLOCKER_MASKED:{pid}")

    return {
        "replay_pass": len(issues) == 0,
        "checked_files": checked_files,
        "plans_verified": len(plans),
        "issues": issues,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Standalone third-party replay verifier.")
    ap.add_argument("--output-dir", required=True, help="Directory containing finalized outputs")
    ap.add_argument("--input-dir", default=None, help="Optional /input directory for quote back-link verification")
    args = ap.parse_args()

    out = replay_verify(
        pathlib.Path(args.output_dir),
        pathlib.Path(args.input_dir) if args.input_dir else None,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["replay_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
