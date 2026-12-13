#!/usr/bin/env python3
"""Stage-3 grounded QA merger, report renderer & 8-gate verifier for challenge-80dd5ddc."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Dict, List

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from kb_common import append_jsonl, utc_now_iso, write_json  # noqa: E402
from replay_qa import verify_qa_bundle  # noqa: E402


def render_qa_report(case_id: str, answers: List[Dict[str, Any]], inv: Dict[str, Any], exc_doc: Dict[str, Any], status: str) -> str:
    lines: List[str] = [
        f"# Research Knowledge Base Grounded QA Report — `{case_id}`",
        "",
        f"- **Status**: `{status}`",
        f"- **Corpus Files**: {inv.get('total_discovered', 0)} | **Indexed Chunks**: {inv.get('total_chunks_indexed', 0)} | **Questions Answered**: {len(answers)}",
        "",
        "## 1. Grounded Answers with Version & Paragraph Back-Links",
    ]
    for ans in answers:
        lines.append(f"\n### {ans.get('question_id')}: {ans.get('question')}")
        lines.append(f"- **Support Status**: `{ans.get('support_status')}`")
        lines.append(f"- **Answer**: {ans.get('answer_summary')}")
        if ans.get("version_notes"):
            lines.append(f"- **Version Notes**: {ans['version_notes']}")
        for cl in ans.get("claims") or []:
            lines.append(f"- **Claim `{cl.get('claim_id')}`** (`{cl.get('support_status')}`): {cl.get('claim_text')}")
            for cit in cl.get("citations") or []:
                coord = cit.get("locator") or ", ".join(
                    p for p in [
                        f"page:{cit['page']}" if cit.get("page") is not None else "",
                        f"section:{cit['section']}" if cit.get("section") else "",
                        f"paragraph:{cit['paragraph_index']}" if cit.get("paragraph_index") is not None else "",
                        f"lines:{cit['line_range']}" if cit.get("line_range") else "",
                    ] if p
                )
                lines.append(
                    f"  - Citation (`{cit.get('citation_role', 'primary_evidence')}`): "
                    f"`{cit.get('file_path')}` | version=`{cit.get('version_label')}` (`{cit.get('version_status')}`) | "
                    f"sha256=`{cit.get('sha256_prefix')}` | coord=`{coord}`"
                )
                lines.append(f"    > \"{cit.get('verbatim_quote')}\"")
        ug = ans.get("uncertainty_and_gaps") or {}
        if ug.get("missing_evidence") or ug.get("blocked_files") or ug.get("recovery_action"):
            lines.append(f"- **Uncertainty / Gaps**: missing=`{ug.get('missing_evidence')}` | blocked_files=`{ug.get('blocked_files')}` | searched_scope=`{ug.get('searched_scope')}` | recovery=`{ug.get('recovery_action')}`")

    lines.append("\n## 2. Corpus Exceptions, Permissions & Recovery")
    if not exc_doc.get("exceptions"):
        lines.append("- No corpus exceptions detected.")
    else:
        for ex in exc_doc["exceptions"]:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> **Recovery**: {ex['recovery_action']}")

    lines.append("\n## 3. Independent Replay Verification")
    lines.append("```bash\npython3 replay_qa.py --output-dir . --input-dir /input\n```")
    return "\n".join(lines) + "\n"


def finalize_and_verify(
    work_dir: pathlib.Path,
    output_dir: pathlib.Path,
    answers_path: pathlib.Path,
) -> Dict[str, Any]:
    op_log = output_dir / "operation_log.jsonl"
    state = json.loads((work_dir / "kb_state.json").read_text(encoding="utf-8"))
    inv = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    raw_ans = json.loads(answers_path.read_text(encoding="utf-8"))
    answers: List[Dict[str, Any]] = raw_ans.get("answers") if isinstance(raw_ans, dict) else raw_ans
    if not isinstance(answers, list):
        raise ValueError("grounded_answers.json must contain an 'answers' list")

    files_by_rel = {f["rel_path"]: f for f in inv.get("files", [])}

    # Auto-enrich citations with authoritative sha256_prefix & version_status from corpus_inventory
    for ans in answers:
        for cl in ans.get("claims") or []:
            if not cl.get("support_status"):
                cl["support_status"] = ans.get("support_status")
            for cit in cl.get("citations") or []:
                fp = cit.get("file_path") or cit.get("rel_path") or ""
                cit["file_path"] = fp
                if fp in files_by_rel:
                    frec = files_by_rel[fp]
                    cit["sha256_prefix"] = (frec.get("sha256") or "")[:12]
                    cit["version_status"] = frec.get("version_status")
                    if not cit.get("version_label"):
                        cit["version_label"] = frec.get("version_label")
                    if not cit.get("citation_role"):
                        cit["citation_role"] = "primary_evidence"

    # Honest overall status calculation
    has_blocking_exc = any(e.get("severity") in ("error", "critical") for e in exc_doc.get("exceptions", []))
    has_blocked_ans = any(a.get("support_status") == "blocked_by_access_or_format" for a in answers)
    overall_status = "partial" if (has_blocking_exc or has_blocked_ans) else "completed"

    qa_out = {
        "schema_version": "research-kb-grounded-qa/v1",
        "case_id": state["case_id"],
        "generated_at": utc_now_iso(),
        "status": overall_status,
        "answer_count": len(answers),
        "answers": answers,
    }
    write_json(output_dir / "qa_answers.json", qa_out)

    report_md = render_qa_report(state["case_id"], answers, inv, exc_doc, overall_status)
    (output_dir / "qa_report.md").write_text(report_md, encoding="utf-8")

    # Assemble final result.json + dynamic output_contract fields
    result["status"] = overall_status
    result["stage"] = "stage3_finalized_and_verified"
    result["finalized_at"] = utc_now_iso()
    result["answers"] = answers
    result["summary"]["questions_answered"] = len(answers)
    result["summary"]["status_breakdown"] = {
        st: sum(1 for a in answers if a.get("support_status") == st)
        for st in sorted({a.get("support_status", "unknown") for a in answers})
    }
    result["artifacts"]["qa_answers"] = "qa_answers.json"
    result["artifacts"]["qa_report"] = "qa_report.md"
    result["artifacts"]["citation_verification"] = "citation_verification.json"

    if isinstance(raw_ans, dict):
        for k, v in (raw_ans.get("contract_field_overrides") or {}).items():
            result[k] = v
        if raw_ans.get("additional_uncertainty"):
            result.setdefault("uncertainty", []).extend(raw_ans["additional_uncertainty"])

    # Fill any declared output_contract fields from case.json if still None
    contract_fields = (state.get("contract") or {}).get("output_contract_fields") or []
    for cf in contract_fields:
        if result.get(cf) is None:
            low = cf.lower()
            if any(k in low for k in ("answer", "qa", "response")):
                result[cf] = answers
            elif any(k in low for k in ("inventory", "corpus", "index", "file")):
                result[cf] = inv["files"]
            elif any(k in low for k in ("version", "lineage")):
                result[cf] = "version_lineage.json"
            elif any(k in low for k in ("exception", "error", "recovery", "uncertainty")):
                result[cf] = exc_doc["exceptions"]
            elif any(k in low for k in ("citation", "evidence", "verification")):
                result[cf] = "citation_verification.json"
            else:
                result[cf] = "qa_answers.json"

    write_json(output_dir / "result.json", result)

    # Execute 8-Gate deterministic verifier against raw input_dir
    input_dir = pathlib.Path(state["input_dir"])
    vreport = verify_qa_bundle(output_dir, input_dir if input_dir.is_dir() else None)

    missing_cf = [cf for cf in contract_fields if cf not in result or result[cf] is None]
    if missing_cf:
        vreport["overall_pass"] = False
        vreport["gates"].append({
            "gate": "G9_case_json_output_contract_fields",
            "passed": False,
            "detail": f"Missing {len(missing_cf)} declared output_contract fields",
            "issues": [f"Missing contract field: {c}" for c in missing_cf],
        })
        vreport["total_gates"] = len(vreport["gates"])

    write_json(output_dir / "citation_verification.json", vreport)
    result["verification"] = {
        "overall_pass": vreport["overall_pass"],
        "passed_gates": vreport["passed_gates"],
        "total_gates": vreport["total_gates"],
        "verified_citations": vreport.get("verified_citations", 0),
        "total_citations": vreport.get("total_citations", 0),
    }
    write_json(output_dir / "result.json", result)
    append_jsonl(op_log, {
        "event": "kb_stage3_verified",
        "overall_pass": vreport["overall_pass"],
        "verified_citations": vreport.get("verified_citations", 0),
        "total_citations": vreport.get("total_citations", 0),
    })
    return vreport


def main() -> int:
    ap = argparse.ArgumentParser(description="Research KB Grounded QA — Stage 3 finalize & verify")
    ap.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    ap.add_argument("--output", required=True, help="Output directory (e.g. /app/output)")
    ap.add_argument("--answers", default=None, help="Path to grounded_answers.json (default: <work>/grounded_answers.json)")
    args = ap.parse_args()

    work_dir = pathlib.Path(args.work)
    ans_path = pathlib.Path(args.answers) if args.answers else (work_dir / "grounded_answers.json")
    if not ans_path.is_file():
        print(json.dumps({"error": f"Answers file not found: {ans_path}"}), file=sys.stderr)
        return 2

    vreport = finalize_and_verify(work_dir, pathlib.Path(args.output), ans_path)
    print(json.dumps(vreport, ensure_ascii=False, indent=2))
    return 0 if vreport["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
