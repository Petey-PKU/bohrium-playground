#!/usr/bin/env python3
"""Verify native QA, source backlinks, retrieval and repairs. Never rewrite result.json."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from doc_extract import audit_input_library, utc_now_iso, validate_output_contract
from evidence import assess
from index_corpus import build_kb_index
from integrity import check_roots, finalize, verify_inputs
from preview import check_previews
from repairs import check_repairs, read, read_log
from search_kb import auto_search
from line_index import index_path, is_native, verify_lines
from line_schema import typed, has_inventory

INVALID = (KeyError, TypeError, IndexError, ValueError, OSError, AttributeError, RecursionError, OverflowError)


def _stable(obj, skip):
    if not isinstance(obj, dict) or not isinstance(obj.get(skip), str):
        raise ValueError("Invalid record")
    return json.dumps({k:v for k,v in obj.items() if k != skip}, sort_keys=True, allow_nan=False)


def _artifacts(out, audit, warnings):
    errors = verify_inputs(audit, out)
    try:
        ops = read_log(out)
        repairs = check_repairs(out, ops, audit)
        expected = dict(build_kb_index(audit), repairs=repairs)
        manifest = dict(audit["manifest_6dim"], repairs=repairs)
        for name, data in [("library_manifest.json", manifest), ("kb_index.json", expected)]:
            if _stable(read(out, name), "generated_at") != _stable(data, "generated_at"):
                errors.append(name + " diverges from source evidence, permissions, roles or verified repairs")
        if not any(op["op"] == "corpus_index" and op.get("status") == "ok"
                   and op.get("indexed_chunks") == expected["chunk_count"] and op.get("total_files") == expected["doc_count"]
                   and op.get("exceptions_detected") == len(audit["exceptions"]) for op in ops):
            errors.append("No matching successful corpus_index event")
        for e in audit["exceptions"]:
            if not any(op["op"] == "exception_detected" and op.get("src") == e["path"] and op.get("code") == e["code"]
                       and op.get("recovery_action") == e["recovery_action"] for op in ops):
                errors.append("Missing exception and recovery event for " + e["path"])
        results, expected_searches = auto_search(expected, audit["workorder"])
        if (out/"search_results.json").is_file() and read(out,"search_results.json") != results:
            errors.append("Search hits do not match the rebuilt index")
        if (out/"search_kb.py").is_file() and (out/"search_kb.py").read_bytes()!=Path(__file__).with_name("lookup.py").read_bytes():
            errors.append("Standalone search program changed")
        if (out/"operations-log.json").is_file() and read(out,"operations-log.json")!=ops:
            errors.append("Operation log snapshot is out of date")
        actual = {_stable(op, "timestamp") for op in ops if op["op"] == "kb_search" and "source" in op}
        for event in expected_searches:
            if _stable(event, "timestamp") not in actual:
                errors.append("Missing or unverifiable search for " + str(event["question_id"]))
        if any(op.get("status") == "failed" for op in ops):
            warnings.append("Failed operation attempts recorded. Review unresolved items and document any limits.")
        for req in audit["workorder"]["required_operations"]:
            kind = req["op"]
            if kind in ("copy", "restore", "alias"):
                intent = {"canonical_target" if k == "canonical" else k:v for k,v in req.items()}
                if kind == "restore":
                    intent["op"] = "copy"
                if not any(all(op.get(k)==v for k,v in intent.items()) for op in repairs):
                    errors.append("Missing verified repair " + json.dumps(req, ensure_ascii=False))
            elif kind in ("index","reindex","build_index","rebuild_index","corpus_index"):
                if req.get("dst") and (read(out, req["dst"]) != read(out, "kb_index.json")):
                    errors.append("Requested index copy does not match indexed content")
            elif kind in ("search", "kb_search"):
                if not any(op["op"] == "kb_search" and op.get("status") == "ok" for op in ops):
                    errors.append("No executed search")
            else:
                warnings.append("Review custom requested operation manually: " + kind)
        errors.extend(check_previews(out, [e for e in ops if e["op"] in ("copy", "render_preview")]))
    except INVALID as exc:
        errors.append("Invalid manifest, index, repair or operation log (" + type(exc).__name__ + "). Re-index or repair from original sources.")
    return errors


def run_verify(input_dir: Path, output_dir: Path, work_dir=None):
    check_roots(input_dir, output_dir, work_dir)
    audit = audit_input_library(input_dir.resolve(), work_dir=work_dir)
    wo = audit["workorder"]
    warnings, errors, ledger, coverage, checks = [], [], [], [], {}
    try:
        result = read(output_dir, "result.json")
        if not isinstance(result, dict):
            raise ValueError("Expected native result object")
        contract = validate_output_contract(result, wo)
        checks["G1_native_output_contract"] = contract
        warnings.extend(contract["warnings"])
        errors.extend(contract["errors"])
        extra = read(output_dir, "evidence_map.json") if (output_dir / "evidence_map.json").exists() else []
        if not isinstance(extra, list):
            raise ValueError("Expected evidence map array")
        if typed(wo) or (index_path(wo) and is_native(wo)):
            bad,ledger,coverage=verify_lines(audit,output_dir,work_dir,result,extra)
            advisories=[]
            evidence=dict(total_citations_verified=len(ledger),passed_citations=len(ledger),**{"pass":not bad})
        else:
            bad, advisories, ledger, coverage, evidence = assess(result, extra, audit)
            if index_path(wo) or has_inventory(wo):
                bad.extend(verify_lines(audit,output_dir,work_dir,result)[0])
        errors.extend(bad)
        warnings.extend(advisories)
        checks["G2_verbatim_citation_backlink"] = evidence
        checks["answer_coverage"] = dict(**{"pass":not bad}, checked_items=len(coverage))
    except INVALID as exc:
        errors.append("Malformed or missing result.json or evidence_map.json (" + type(exc).__name__ + ")")
    artifacts = _artifacts(output_dir, audit, warnings)
    checks["G3_six_dim_manifest_index_and_ops"] = {"pass":not artifacts, "errors":artifacts}
    errors.extend(artifacts)
    if not (output_dir / "qa_report.md").is_file():
        warnings.append("No readable qa_report.md. Supply a human-readable handover where permitted.")
    report = dict(audited_at=utc_now_iso(), case_id=wo["case_id"], overall_pass=not errors,
                  scope="Structured answer coverage, source spans, provenance, operation receipts and artifacts. Review semantic entailment, prose-only instructions, disclosure and support judgments separately.",
                  hard_error_count=len(errors), warning_count=len(warnings), hard_errors=errors, warnings=warnings,
                  verified_evidence_ledger=ledger, answer_coverage=coverage, checks=checks)
    finalize(output_dir, "citation_audit.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work", type=Path, help="Reuse the extraction cache and version_decisions.json")
    args = parser.parse_args()
    report = run_verify(args.input, args.output, args.work)
    checks = report["checks"].get("G2_verbatim_citation_backlink", {})
    print("[verify_qa]", "PASS" if report["overall_pass"] else "NEEDS_FIX",
          f"citations={checks.get('passed_citations',0)}/{checks.get('total_citations_verified',0)}",
          f"items={len(report['answer_coverage'])} errors={report['hard_error_count']} warnings={report['warning_count']}")
    for entry in report["hard_errors"][:30]:
        print("ERROR", entry)
    for entry in report["warnings"][:10]:
        print("Review", entry)
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except INVALID as exc:
        print("Unable to seal audit. Check roots, permissions and data:", type(exc).__name__, file=sys.stderr)
        raise SystemExit(2)
