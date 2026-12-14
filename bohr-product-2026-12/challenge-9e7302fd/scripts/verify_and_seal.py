#!/usr/bin/env python3
"""Step 3 Strictly Read-Only Verifier & Input-Bound Reproducibility Sealer (v3.1)
for methods-stats-auditor (challenge-9e7302fd).

v3.1 hardening:
1. NEVER mutates `/app/output/result.json`; ALWAYS emits `result_mutated: false` (even on missing/bad JSON).
2. Enforces input-manifest path containment (blocks absolute paths & `..` traversal citing output files!).
3. Every `confirmed_numeric_or_method_error` MUST carry at least ONE evidence object that actually
   passes input-manifest membership AND boundary-safe substantive quote verification.
4. Full C3 ledger verification: requires `statistical_verification_ledger.json`, verifies statcheck
   (selected tail precision, classification, severity), CI classification, k/N percentage consistency,
   and table-total arithmetic consistency.
5. Records `verification_overall_pass` inside `audit_manifest.json` and hashes `verification_report.json`
   so `replay_stats_audit.py` can NEVER pass on a failed verification seal.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
import json
import pathlib
import shutil
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_core import parse_native_contract, validate_native_result
from review_common import (
    VALID_FINDING_TYPES,
    VALID_SEVERITIES,
    append_jsonl,
    extract_document,
    sha256_file,
    utc_now_iso,
    verify_quote_in_text,
    write_json,
)
from stat_math import evaluate_ci_consistency, evaluate_percentage_consistency, evaluate_statcheck


def _esc_ptr(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _collect_evidence_dicts(obj: Any, pointer: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    """Locate ALL evidence objects anywhere in result.json (including under `verification`)."""
    found: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(obj, dict):
        has_src = any(k in obj for k in ("source_file", "file"))
        has_q = any(k in obj for k in ("verbatim_quote", "quote"))
        if has_q or (has_src and "locator" in obj):
            found.append((pointer or "/", obj))
        for k, v in obj.items():
            if k == "statistical_verification":
                continue
            found.extend(_collect_evidence_dicts(v, f"{pointer}/{_esc_ptr(str(k))}"))
    elif isinstance(obj, list):
        for idx, it in enumerate(obj):
            found.extend(_collect_evidence_dicts(it, f"{pointer}/{idx}"))
    return found


def _collect_finding_dicts(obj: Any, pointer: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    found: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(obj, dict):
        if "finding_type" in obj or ("severity" in obj and ("title" in obj or "rationale" in obj or "finding_id" in obj)):
            found.append((pointer or "/", obj))
        for k, v in obj.items():
            if k == "statistical_verification":
                continue
            found.extend(_collect_finding_dicts(v, f"{pointer}/{_esc_ptr(str(k))}"))
    elif isinstance(obj, list):
        for idx, it in enumerate(obj):
            found.extend(_collect_finding_dicts(it, f"{pointer}/{idx}"))
    return found


def _resolve_input_source(
    sf: str,
    input_dir: pathlib.Path,
    allowed_rel_paths: Optional[Set[str]],
) -> Tuple[Optional[pathlib.Path], Optional[str]]:
    """Strictly confine evidence source_file references inside input_dir (no absolute paths or traversal!)."""
    base = sf.split("#", 1)[0].strip()
    if not base:
        return None, "EMPTY_SOURCE_FILE"
    p_rel = pathlib.Path(base)
    if p_rel.is_absolute() or ".." in p_rel.parts:
        return None, "EVIDENCE_PATH_OUTSIDE_INPUT"
    norm_rel = p_rel.as_posix().lstrip("./")
    if allowed_rel_paths is not None and norm_rel not in allowed_rel_paths:
        return None, "EVIDENCE_SOURCE_NOT_IN_INPUT_MANIFEST"
    in_resolved = input_dir.resolve()
    cand = (input_dir / p_rel).resolve()
    try:
        cand.relative_to(in_resolved)
    except ValueError:
        return None, "EVIDENCE_PATH_OUTSIDE_INPUT"
    if not cand.is_file():
        return None, "EVIDENCE_SOURCE_NOT_FOUND"
    return cand, None


def verify_and_seal(
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    *,
    result_path: Optional[pathlib.Path] = None,
    input_dir_override: Optional[pathlib.Path] = None,
) -> Dict[str, Any]:
    canonical_res = (output_dir / "result.json").resolve()
    res_p = (result_path or (output_dir / "result.json")).resolve()
    state_p = work_dir / "inspect_state.json"

    state: Dict[str, Any] = {}
    if state_p.is_file():
        state = json.loads(state_p.read_text(encoding="utf-8"))

    input_dir = input_dir_override or (pathlib.Path(state["input_dir"]) if state.get("input_dir") else pathlib.Path("/input"))
    contract = state.get("contract") or parse_native_contract(input_dir)
    unreadable_count = int(state.get("unreadable_count", 0))
    early_ckpt_sha = state.get("early_checkpoint_sha256")
    allowed_inputs: Optional[Set[str]] = (
        {item["source_file"] for item in state["input_manifest"]}
        if state.get("input_manifest")
        else None
    )

    hard_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []

    def _fail_early(code: str, msg: str, hint: str) -> Dict[str, Any]:
        err = {"code": code, "pointer": "/", "message": msg, "fix_hint": hint}
        rep = {
            "verified_at": utc_now_iso(),
            "version": "3.1",
            "case_id": contract.get("case_id", "unknown"),
            "result_path": str(res_p),
            "result_mutated": False,
            "overall_pass": False,
            "hard_error_count": 1,
            "warning_count": 0,
            "checks": [{"check": "C1_native_contract_and_honesty", "pass": False, "hard_errors": [err], "warnings": []}],
            "hard_errors": [err],
            "warnings": [],
        }
        write_json(output_dir / "verification_report.json", rep)
        return rep

    if res_p != canonical_res:
        return _fail_early(
            "NON_CANONICAL_RESULT_PATH",
            f"--result ({res_p}) does not match canonical deliverable ({canonical_res}).",
            "Verify and seal the canonical /app/output/result.json directly.",
        )

    if not res_p.is_file() or res_p.stat().st_size == 0:
        return _fail_early("MISSING_RESULT_JSON", f"Missing or empty result file: {res_p}", "Write valid native JSON to /app/output/result.json.")

    try:
        result_obj = json.loads(res_p.read_text(encoding="utf-8"))
    except Exception as exc:
        return _fail_early("INVALID_RESULT_JSON", f"result.json is not valid JSON: {exc}", "Fix JSON syntax in /app/output/result.json.")

    # ---- C1: Native contract, required files, anti-TODO, untouched-checkpoint & honest status ----
    c1 = validate_native_result(result_obj, contract, output_dir, unreadable_count=unreadable_count)
    if early_ckpt_sha and sha256_file(res_p) == early_ckpt_sha:
        c1["hard_errors"].append({
            "code": "UNMODIFIED_STEP1_CHECKPOINT",
            "pointer": "/",
            "message": "result.json is still byte-identical to the untouched Step 1 early checkpoint.",
            "fix_hint": "Complete Step 2 review and write grounded native findings to /app/output/result.json.",
        })
        c1["pass"] = False
    checks.append({
        "check": "C1_native_contract_and_honesty",
        "pass": c1["pass"],
        "hard_errors": c1["hard_errors"],
        "warnings": c1["warnings"],
    })
    hard_errors.extend(c1["hard_errors"])
    warnings.extend(c1["warnings"])

    # ---- C2: Evidence grounding & finding calibration ----
    c2_hard: List[Dict[str, Any]] = []
    c2_warn: List[Dict[str, Any]] = []
    text_cache: Dict[str, Tuple[bool, str, Optional[str]]] = {}

    def load_verified_source(sf: str) -> Tuple[bool, str, Optional[str]]:
        if sf in text_cache:
            return text_cache[sf]
        resolved, err_code = _resolve_input_source(sf, input_dir, allowed_inputs)
        if err_code or resolved is None:
            text_cache[sf] = (False, "", err_code or "EVIDENCE_SOURCE_NOT_FOUND")
            return text_cache[sf]
        rel = sf.split("#", 1)[0].strip()
        doc = extract_document(resolved, rel)
        ok = doc["parse_status"] in ("ok", "partial_scanned_pages") and bool(doc["text"])
        text_cache[sf] = (ok, doc["text"], None if ok else (doc.get("error_code") or "EVIDENCE_SOURCE_UNREADABLE"))
        return text_cache[sf]

    def verify_one_evidence(ptr: str, ev: Dict[str, Any]) -> bool:
        sf = str(ev.get("source_file") or ev.get("file") or ev.get("source") or "").strip()
        q = str(ev.get("verbatim_quote") if "verbatim_quote" in ev else ev.get("quote", "")).strip()
        if not sf:
            c2_hard.append({
                "code": "EVIDENCE_MISSING_SOURCE_FILE",
                "pointer": ptr,
                "message": "Evidence item is missing source_file.",
                "fix_hint": f"Add a valid relative /input source_file at {ptr}.",
            })
            return False
        if not q:
            c2_hard.append({
                "code": "EVIDENCE_EMPTY_QUOTE",
                "pointer": ptr,
                "message": f"Evidence item for '{sf}' has an empty or whitespace-only quote.",
                "fix_hint": f"Copy a real substantive verbatim quote from '{sf}' at {ptr}.",
            })
            return False
        ok, stext, err_code = load_verified_source(sf)
        if not ok:
            c2_hard.append({
                "code": err_code or "EVIDENCE_SOURCE_UNREADABLE",
                "pointer": ptr,
                "message": f"Cited source_file '{sf}' failed input verification ({err_code}).",
                "fix_hint": f"Cite an actual relative file inside /input at {ptr}.",
            })
            return False
        m = verify_quote_in_text(q, stext)
        if not m["matched"]:
            c2_hard.append({
                "code": f"EVIDENCE_{m['reason']}",
                "pointer": ptr,
                "message": f"Quote failed verification in '{sf}' ({m['reason']}): {q[:90]!r}",
                "fix_hint": f"Copy an exact substantive quote (>=3 alnum chars, preserving signs/operators) verbatim from '{sf}'.",
            })
            return False
        return True

    ev_status_by_ptr: Dict[str, bool] = {}
    quotes_verified = 0
    for ptr, ev in _collect_evidence_dicts(result_obj):
        passed = verify_one_evidence(ptr, ev)
        ev_status_by_ptr[ptr] = passed
        if passed:
            quotes_verified += 1

    findings = _collect_finding_dicts(result_obj)
    for ptr, fd in findings:
        ft = fd.get("finding_type")
        sv = fd.get("severity")
        if ft is not None and ft not in VALID_FINDING_TYPES:
            c2_warn.append({
                "code": "NON_STANDARD_FINDING_TYPE",
                "pointer": f"{ptr}/finding_type",
                "message": f"finding_type={ft!r} is outside standard taxonomy (allowed if native schema specifies custom enum).",
                "fix_hint": "Keep native schema enum if specified; otherwise use standard taxonomy.",
            })
        if sv is not None and sv not in VALID_SEVERITIES:
            c2_warn.append({
                "code": "NON_STANDARD_SEVERITY",
                "pointer": f"{ptr}/severity",
                "message": f"severity={sv!r} is outside standard scale.",
                "fix_hint": "Keep native schema enum if specified; otherwise use critical/major/minor/advisory/none.",
            })
        if ft == "confirmed_numeric_or_method_error":
            evs = fd.get("evidence") or []
            verified_ev_found = False
            if isinstance(evs, list):
                for idx, e in enumerate(evs):
                    if isinstance(e, dict):
                        eptr = f"{ptr}/evidence/{idx}"
                        if eptr in ev_status_by_ptr:
                            if ev_status_by_ptr[eptr]:
                                verified_ev_found = True
                        else:
                            if verify_one_evidence(eptr, e):
                                verified_ev_found = True
                                quotes_verified += 1
            if not verified_ev_found:
                c2_hard.append({
                    "code": "UNGROUNDED_CONFIRMED_ERROR",
                    "pointer": ptr,
                    "message": "confirmed_numeric_or_method_error lacks at least one verified input-bound verbatim quote.",
                    "fix_hint": f"Attach a valid relative /input source_file + verified substantive verbatim_quote under {ptr}/evidence.",
                })
        if ft in ("verified_consistent", "needs_human_verification") and sv is not None and sv != "none":
            c2_hard.append({
                "code": "SEVERITY_MISCALIBRATION",
                "pointer": f"{ptr}/severity",
                "message": f"{ft} must have severity='none', got {sv!r}.",
                "fix_hint": f"Set {ptr}/severity to 'none'.",
            })
        if ft == "advisory_suggestion" and sv in ("critical", "major"):
            c2_hard.append({
                "code": "ADVISORY_SEVERITY_INFLATION",
                "pointer": f"{ptr}/severity",
                "message": f"advisory_suggestion cannot have severity={sv!r}.",
                "fix_hint": f"Downgrade {ptr}/severity to 'advisory' or 'minor'.",
            })
        if ft == "unreported_or_missing_evidence" and sv == "critical":
            c2_warn.append({
                "code": "MISSING_INFO_LABELED_CRITICAL",
                "pointer": f"{ptr}/severity",
                "message": "unreported_or_missing_evidence labeled 'critical'; verify missing reporting genuinely invalidates primary conclusions.",
                "fix_hint": "Prefer 'major' or 'minor' unless absence proves a fatal flaw.",
            })

    checks.append({
        "check": "C2_evidence_grounding_and_calibration",
        "pass": len(c2_hard) == 0,
        "quotes_verified": quotes_verified,
        "findings_checked": len(findings),
        "hard_errors": c2_hard,
        "warnings": c2_warn,
    })
    hard_errors.extend(c2_hard)
    warnings.extend(c2_warn)

    # ---- C3: Full-precision statistical ledger integrity ----
    c3_hard: List[Dict[str, Any]] = []
    c3_warn: List[Dict[str, Any]] = []
    ledger_p = output_dir / "statistical_verification_ledger.json"
    ledger_checked = 0
    if not ledger_p.is_file() or ledger_p.stat().st_size == 0:
        c3_hard.append({
            "code": "MISSING_STATISTICAL_LEDGER",
            "pointer": "/statistical_verification_ledger.json",
            "message": "Missing or empty /app/output/statistical_verification_ledger.json.",
            "fix_hint": "Ensure Step 1 inspect_and_index.py was run against /input.",
        })
    else:
        try:
            ledger = json.loads(ledger_p.read_text(encoding="utf-8"))
            req_lkeys = ("statcheck_checks", "ci_checks", "percentage_checks", "table_total_checks")
            if not isinstance(ledger, dict) or not all(isinstance(ledger.get(k), list) for k in req_lkeys):
                c3_hard.append({
                    "code": "INVALID_LEDGER_STRUCTURE",
                    "pointer": "/statistical_verification_ledger.json",
                    "message": f"Ledger missing required list sections {req_lkeys}.",
                    "fix_hint": "Regenerate statistical_verification_ledger.json cleanly via inspect_and_index.py.",
                })
            else:
                for idx, sc in enumerate(ledger["statcheck_checks"]):
                    re_ev = evaluate_statcheck(
                        sc["test_type"], str(sc["stat_reported"]), sc["p_operator"],
                        str(sc["p_reported"]), df1=sc.get("df1"), df2=sc.get("df2"),
                        tailed=str(sc.get("tailed_assumed") or "two"),
                    )
                    ledger_checked += 1
                    ref_p = sc.get("p_selected_exact_full", sc.get("p_exact_full", sc.get("p_recomputed_two_tailed")))
                    re_p = re_ev.get("p_selected_exact_full")
                    if ref_p is not None and re_p is not None:
                        if abs(float(ref_p) - float(re_p)) > 1e-5:
                            c3_hard.append({
                                "code": "LEDGER_STATCHECK_DRIFT",
                                "pointer": f"/statcheck_checks/{idx}",
                                "message": f"Ledger p={ref_p} != recomputed {re_p}",
                                "fix_hint": "Regenerate ledger via inspect_and_index.py.",
                            })
                    if sc.get("classification") != re_ev.get("classification") or sc.get("severity") != re_ev.get("severity"):
                        c3_hard.append({
                            "code": "LEDGER_STATCHECK_CLASSIFICATION_DRIFT",
                            "pointer": f"/statcheck_checks/{idx}",
                            "message": f"Ledger ({sc.get('classification')}/{sc.get('severity')}) != recomputed ({re_ev.get('classification')}/{re_ev.get('severity')}).",
                            "fix_hint": "Do not hand-edit deterministic ledger classifications.",
                        })
                for idx, ci in enumerate(ledger["ci_checks"]):
                    ci_b = ci.get("ci") or []
                    if len(ci_b) == 2:
                        re_ci = evaluate_ci_consistency(
                            float(ci["estimate"]), float(ci_b[0]), float(ci_b[1]),
                            scale=str(ci.get("scale", "linear")),
                            p_value=float(ci["p_value"]) if ci.get("p_value") is not None else None,
                            p_op=str(ci.get("p_op") or "="),
                            p_binding_confidence=str(ci.get("p_binding_confidence") or "direct"),
                        )
                        ledger_checked += 1
                        got_codes = sorted(i.get("code") for i in (ci.get("issues") or []) if isinstance(i, dict))
                        exp_codes = sorted(i.get("code") for i in re_ci.get("issues") or [])
                        if ci.get("classification") != re_ci.get("classification") or got_codes != exp_codes:
                            c3_hard.append({
                                "code": "LEDGER_CI_DRIFT",
                                "pointer": f"/ci_checks/{idx}",
                                "message": f"Ledger CI ({ci.get('classification')}, {got_codes}) != recomputed ({re_ci.get('classification')}, {exp_codes}).",
                                "fix_hint": "Regenerate ledger cleanly.",
                            })
                for idx, pc in enumerate(ledger["percentage_checks"]):
                    re_pc = evaluate_percentage_consistency(int(pc["k"]), int(pc["n"]), str(pc["reported_pct"]))
                    ledger_checked += 1
                    if (
                        re_pc["consistent"] != pc.get("consistent")
                        or re_pc["classification"] != pc.get("classification")
                        or re_pc["severity"] != pc.get("severity")
                    ):
                        c3_hard.append({
                            "code": "LEDGER_PCT_DRIFT",
                            "pointer": f"/percentage_checks/{idx}",
                            "message": f"Ledger pct ({pc.get('consistent')}/{pc.get('classification')}/{pc.get('severity')}) != recomputed ({re_pc['consistent']}/{re_pc['classification']}/{re_pc['severity']}).",
                            "fix_hint": "Re-verify k/N percentage with stat_verify_cli.py pct.",
                        })
                for idx, tc in enumerate(ledger["table_total_checks"]):
                    ledger_checked += 1
                    try:
                        re_sum = Decimal(str(tc["recomputed_sum"]))
                        decl = Decimal(str(tc["declared_total"]))
                        diff = abs(re_sum - decl)
                        tol = Decimal(str(tc.get("tolerance_used", "0.5")))
                        exp_cons = diff <= tol
                        exp_cls = "verified" if exp_cons else "contradiction"
                        if exp_cons != bool(tc.get("consistent")) or tc.get("classification") != exp_cls:
                            c3_hard.append({
                                "code": "LEDGER_TABLE_TOTAL_DRIFT",
                                "pointer": f"/table_total_checks/{idx}",
                                "message": f"Table ({tc.get('consistent')}/{tc.get('classification')}) != recomputed ({exp_cons}/{exp_cls}).",
                                "fix_hint": "Regenerate table ledger cleanly.",
                            })
                    except Exception as exc:
                        c3_hard.append({
                            "code": "LEDGER_TABLE_PARSE_ERROR",
                            "pointer": f"/table_total_checks/{idx}",
                            "message": f"Invalid numeric fields in table_total_checks[{idx}]: {exc}",
                            "fix_hint": "Regenerate ledger cleanly.",
                        })
        except Exception as exc:
            c3_hard.append({
                "code": "LEDGER_PARSE_ERROR",
                "pointer": "/statistical_verification_ledger.json",
                "message": f"Failed to verify ledger: {exc}",
                "fix_hint": "Ensure statistical_verification_ledger.json is valid JSON.",
            })

    checks.append({
        "check": "C3_statistical_recomputation_integrity",
        "pass": len(c3_hard) == 0,
        "ledger_entries_checked": ledger_checked,
        "hard_errors": c3_hard,
        "warnings": c3_warn,
    })
    hard_errors.extend(c3_hard)
    warnings.extend(c3_warn)

    # ---- C4: Input-bound reproducibility seal & standalone replay ----
    replay_src = SCRIPT_DIR / "replay_stats_audit.py"
    if replay_src.is_file():
        shutil.copy2(replay_src, output_dir / "replay_stats_audit.py")

    overall_pass = len(hard_errors) == 0
    report = {
        "verified_at": utc_now_iso(),
        "version": "3.1",
        "case_id": contract["case_id"],
        "result_path": str(res_p),
        "result_mutated": False,
        "overall_pass": overall_pass,
        "hard_error_count": len(hard_errors),
        "warning_count": len(warnings),
        "checks": checks,
        "hard_errors": hard_errors,
        "warnings": warnings,
    }
    write_json(output_dir / "verification_report.json", report)

    append_jsonl(output_dir / "audit_log.jsonl", {
        "ts": utc_now_iso(),
        "event": "step3_verify_and_seal",
        "overall_pass": overall_pass,
        "hard_error_count": len(hard_errors),
        "warning_count": len(warnings),
    })

    input_hashes: Dict[str, Optional[str]] = {}
    if state.get("input_manifest"):
        for item in state["input_manifest"]:
            input_hashes[item["source_file"]] = item.get("sha256")
    elif input_dir.is_dir():
        for fp in sorted(p for p in input_dir.rglob("*") if p.is_file()):
            rel = fp.relative_to(input_dir).as_posix()
            try:
                input_hashes[rel] = sha256_file(fp)
            except Exception:
                input_hashes[rel] = None

    exclude_names = {"SHA256SUMS.txt", "audit_manifest.json"}
    output_hashes: Dict[str, str] = {}
    for fp in sorted(p for p in output_dir.rglob("*") if p.is_file()):
        rel = fp.relative_to(output_dir).as_posix()
        if rel in exclude_names:
            continue
        output_hashes[rel] = sha256_file(fp)

    manifest = {
        "version": "3.1",
        "sealed_at": utc_now_iso(),
        "case_id": contract["case_id"],
        "verification_overall_pass": overall_pass,
        "early_checkpoint_sha256": early_ckpt_sha,
        "input_dir_recorded": str(input_dir),
        "unreadable_count": unreadable_count,
        "contract_snapshot": {
            "required_fields": contract.get("required_fields") or [],
            "additional_properties_allowed": contract.get("additional_properties_allowed", True),
            "required_files": contract.get("required_files") or [],
        },
        "input_sha256": input_hashes,
        "output_sha256": output_hashes,
    }
    write_json(output_dir / "audit_manifest.json", manifest)

    sum_lines = [f"{h}  {rel}" for rel, h in sorted(output_hashes.items())]
    sum_lines.append(f"{sha256_file(output_dir / 'audit_manifest.json')}  audit_manifest.json")
    (output_dir / "SHA256SUMS.txt").write_text("\n".join(sorted(sum_lines, key=lambda x: x.split(None, 1)[1])) + "\n", encoding="utf-8")

    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Step 3 read-only verifier & input-bound reproducibility sealer (v3.1).")
    ap.add_argument("--work", required=True, help="Path to /app/work")
    ap.add_argument("--output", required=True, help="Path to /app/output")
    ap.add_argument("--result", default=None, help="Optional explicit path to result.json (default: <output>/result.json)")
    ap.add_argument("--input", default=None, help="Optional explicit path to /input")
    args = ap.parse_args()

    rep = verify_and_seal(
        pathlib.Path(args.work),
        pathlib.Path(args.output),
        result_path=pathlib.Path(args.result) if args.result else None,
        input_dir_override=pathlib.Path(args.input) if args.input else None,
    )
    print(json.dumps({
        "overall_pass": rep["overall_pass"],
        "result_mutated": rep.get("result_mutated", False),
        "hard_error_count": rep["hard_error_count"],
        "warning_count": rep["warning_count"],
        "hard_errors": rep["hard_errors"],
        "warnings": rep["warnings"],
    }, ensure_ascii=False, indent=2))
    return 0 if rep["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
