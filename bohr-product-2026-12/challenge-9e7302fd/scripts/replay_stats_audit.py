#!/usr/bin/env python3
"""Standalone zero-dependency third-party replay verifier for methods-stats-auditor."""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
from typing import Any, Dict, List, Optional


REQUIRED_FACETS = [
    "study_design",
    "variable_definitions",
    "statistical_methods",
    "sample_size_and_power",
    "results_reporting",
]


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()


def replay_verify(output_dir: pathlib.Path, input_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    issues: List[str] = []
    sums_p = output_dir / "SHA256SUMS.txt"
    checked = 0
    if not sums_p.is_file():
        issues.append("MISSING_SHA256SUMS")
    else:
        for line in sums_p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            parts = s.split(None, 1)
            if len(parts) != 2:
                issues.append(f"MALFORMED_HASH_LINE:{s}")
                continue
            exp_h, rel = parts[0], parts[1].strip()
            fp = output_dir / rel
            if not fp.is_file():
                issues.append(f"MISSING_FILE:{rel}")
                continue
            checked += 1
            if _sha256(fp) != exp_h:
                issues.append(f"TAMPER_DETECTED:{rel}")

    res_p = output_dir / "result.json"
    if not res_p.is_file():
        issues.append("MISSING_RESULT_JSON")
        return {"replay_pass": False, "checked_files": checked, "issues": issues}

    res = json.loads(res_p.read_text(encoding="utf-8"))
    if not res.get("case_id"):
        issues.append("MISSING_CASE_ID")
    present_f = {fa.get("facet") for fa in (res.get("facet_assessments") or [])}
    miss_f = [f for f in REQUIRED_FACETS if f not in present_f]
    if miss_f:
        issues.append(f"MISSING_FACETS:{miss_f}")

    for fd in (res.get("findings") or []):
        fid = fd.get("finding_id", "unknown")
        ft = fd.get("finding_type")
        sv = fd.get("severity")
        if ft in ("verified_consistent", "needs_human_verification") and sv != "none":
            issues.append(f"REPLAY_SEVERITY_MISMATCH:{fid}")
        if ft == "confirmed_numeric_or_method_error":
            evs = fd.get("evidence") or []
            if not any(isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote") for e in evs):
                issues.append(f"REPLAY_UNGROUNDED_ERROR:{fid}")
        if input_dir:
            for e in (fd.get("evidence") or []):
                if isinstance(e, dict) and e.get("source_file") and e.get("verbatim_quote"):
                    sf = str(e["source_file"]).split("#", 1)[0]
                    tp = input_dir / sf
                    if tp.is_file() and tp.suffix.lower() in (".md", ".txt", ".json", ".csv", ".tsv"):
                        raw = tp.read_text(encoding="utf-8", errors="replace")
                        if _norm(str(e["verbatim_quote"])) not in _norm(raw):
                            issues.append(f"REPLAY_QUOTE_NOT_FOUND:{fid}:{sf}")

    return {
        "replay_pass": len(issues) == 0,
        "checked_files": checked,
        "findings_verified": len(res.get("findings") or []),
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
