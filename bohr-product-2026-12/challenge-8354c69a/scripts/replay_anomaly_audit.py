#!/usr/bin/env python3
"""Standalone zero-dependency third-party replay verifier for experiment-anomaly-attributor."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
from typing import Any, Dict, List, Optional


REQUIRED_SIX = [
    "hypotheses_and_variables",
    "controls",
    "equipment_and_materials",
    "timeline_cost",
    "parameter_ranges",
    "risks_and_anomalies",
]


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def replay_verify(output_dir: pathlib.Path, input_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    issues: List[str] = []
    sums_p = output_dir / "SHA256SUMS.txt"
    checked = 0
    if not sums_p.is_file():
        issues.append("MISSING_SHA256SUMS")
    else:
        for ln in sums_p.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if not s:
                continue
            parts = s.split(None, 1)
            if len(parts) != 2:
                issues.append(f"MALFORMED_HASH_LINE:{s}")
                continue
            exp, rel = parts[0], parts[1].strip()
            fp = output_dir / rel
            if not fp.is_file():
                issues.append(f"MISSING_FILE:{rel}")
                continue
            checked += 1
            if _sha256(fp) != exp:
                issues.append(f"TAMPER_DETECTED:{rel}")

    res_p = output_dir / "result.json"
    if not res_p.is_file():
        issues.append("MISSING_RESULT_JSON")
        return {"replay_pass": False, "checked_files": checked, "issues": issues}

    res = json.loads(res_p.read_text(encoding="utf-8"))
    if not res.get("case_id"):
        issues.append("MISSING_CASE_ID")
    six = res.get("six_elements_crossref") or {}
    miss = [k for k in REQUIRED_SIX if not str(six.get(k) or "").strip()]
    if miss:
        issues.append(f"MISSING_SIX_ELEMENTS:{miss}")

    for a in (res.get("anomalies") or []):
        if not a.get("source_file") or not a.get("locator") or not a.get("threshold_used"):
            issues.append(f"REPLAY_ANOMALY_NO_PROVENANCE:{a.get('anomaly_id')}")
        if input_dir and a.get("source_file") and a["source_file"] != "raw_trace_cohort":
            if not (input_dir / a["source_file"]).is_file():
                issues.append(f"REPLAY_MISSING_INPUT:{a['source_file']}")

    for c in (res.get("candidate_causes") or []):
        if not c.get("supporting_evidence") or not c.get("excluding_or_counter_evidence") or not c.get("correlation_vs_causation_risk"):
            issues.append(f"REPLAY_INCOMPLETE_CAUSE:{c.get('cause_id')}")

    return {
        "replay_pass": len(issues) == 0,
        "checked_files": checked,
        "anomalies_verified": len(res.get("anomalies") or []),
        "causes_verified": len(res.get("candidate_causes") or []),
        "issues": issues,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--input-dir", default=None)
    args = ap.parse_args()
    out = replay_verify(pathlib.Path(args.output_dir), pathlib.Path(args.input_dir) if args.input_dir else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["replay_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
