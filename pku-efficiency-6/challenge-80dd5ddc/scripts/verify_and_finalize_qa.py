#!/usr/bin/env python3
"""Stage-4 evidence_id Citation Builder, Clean State Rebuilder & 8-Gate Verifier (v2.0.1).

Key v2.0.1 guarantees:
- Programmatically resolves `{evidence_id, citation_role, quote_anchor}` into complete authoritative
  citations preserving XLSX sheet+row+cell_range, PDF page+para+ocr_derived, and exact CSV/text lines!
- Guards against numeric boundary slicing (e.g. slicing '740 °C' from '-740 °C' or '1740 °C') and
  recovers true original raw_text substrings even under whitespace normalization!
- Rebuilds result.json FRESH with protected core system keys (contract_field_values can NEVER
  overwrite case_id, status, answers, summary, artifacts, or verification!).
- Always writes provisional status='partial' BEFORE verification and re-verifies locked final status
  so citation_verification.json and independent replay_qa.py match 100%!
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from kb_common import append_jsonl, normalize_for_quote, utc_now_iso, write_json_atomic, write_text_atomic  # noqa: E402
from replay_qa import verify_qa_bundle  # noqa: E402

_TEXT_LINE_KINDS = {"text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"}
_PROTECTED_SYSTEM_KEYS = {
    "case_id", "status", "stage", "finalized_at", "summary", "answers",
    "artifacts", "sources", "uncertainty", "change_records", "verification",
}


def _check_numeric_boundary(raw: str, s_off: int, e_off: int) -> Optional[str]:
    """Reject quote_anchor that slices off a leading sign or digit from a number (fixes B-P0-03!)."""
    seg = raw[s_off:e_off]
    if not seg:
        return None
    if seg[0].isdigit() and s_off > 0:
        prev = raw[s_off - 1]
        if prev.isdigit() or prev in (".", "-", "\u2212", "+"):
            return f"ERR_ANCHOR_TRUNCATED_NUMBER: quote_anchor '{seg[:40]}' slices off leading '{prev}' in source text; include the complete signed number."
    if seg[-1].isdigit() and e_off < len(raw):
        nxt = raw[e_off]
        if nxt.isdigit() or (nxt == "." and e_off + 1 < len(raw) and raw[e_off + 1].isdigit()):
            return f"ERR_ANCHOR_TRUNCATED_NUMBER: quote_anchor '{seg[:40]}' slices off trailing '{nxt}' in source text; include the complete number."
    return None


def _normalized_span_in_raw(raw: str, anc: str) -> Optional[Tuple[int, int]]:
    """Find whitespace-normalized match of `anc` inside `raw`, returning EXACT (s_off, e_off) in `raw`!"""
    # Build mapping from normalized whitespace-collapsed characters back to raw indices
    norm_chars: List[str] = []
    idx_map: List[int] = []
    prev_space = True
    for i, ch in enumerate(raw):
        ch_n = unicodedata.normalize("NFKC", ch)
        if ch_n.isspace():
            if not prev_space:
                norm_chars.append(" ")
                idx_map.append(i)
                prev_space = True
        else:
            for c2 in ch_n:
                norm_chars.append(c2)
                idx_map.append(i)
            prev_space = False
    if norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        idx_map.pop()
    n_raw = "".join(norm_chars)
    n_anc = normalize_for_quote(anc)
    if not n_anc:
        return None
    pos = n_raw.find(n_anc)
    if pos == -1:
        return None
    end_pos = pos + len(n_anc) - 1
    if pos >= len(idx_map) or end_pos >= len(idx_map):
        return None
    return (idx_map[pos], idx_map[end_pos] + 1)


def _locate_anchor_in_chunk(chunk: Dict[str, Any], anchor: Optional[str]) -> Tuple[str, Optional[str], Optional[str]]:
    """Return (verbatim_quote, refined_line_range, error_or_None)."""
    raw = chunk.get("raw_text") or chunk.get("text") or ""
    base_lr = chunk.get("line_range")
    kind = str(chunk.get("detected_kind") or "").lower()
    can_refine_lines = (kind in _TEXT_LINE_KINDS) and (chunk.get("line_start") is not None)

    if not anchor or not str(anchor).strip():
        return raw.strip(), base_lr, None

    anc = str(anchor).strip()
    occurrences: List[Tuple[int, int]] = []
    start = 0
    while True:
        idx = raw.find(anc, start)
        if idx == -1:
            break
        occurrences.append((idx, idx + len(anc)))
        start = idx + 1

    if len(occurrences) > 1:
        return anc, base_lr, f"ERR_AMBIGUOUS_ANCHOR: '{anc[:50]}' occurs {len(occurrences)} times in {chunk['evidence_id']}; provide a longer unique quote_anchor."

    if len(occurrences) == 1:
        s_off, e_off = occurrences[0]
        bnd_err = _check_numeric_boundary(raw, s_off, e_off)
        if bnd_err:
            return raw[s_off:e_off], base_lr, bnd_err
        refined_lr = base_lr
        if can_refine_lines:
            l_start = int(chunk["line_start"]) + raw[:s_off].count("\n")
            l_end = int(chunk["line_start"]) + raw[: max(s_off, e_off - 1)].count("\n")
            refined_lr = f"L{l_start}-L{l_end}"
        return raw[s_off:e_off], refined_lr, None

    # Normalized fallback: recover TRUE raw substring via character offset map (NEVER emit forged whitespace!)
    span = _normalized_span_in_raw(raw, anc)
    if span is not None:
        s_off, e_off = span
        bnd_err = _check_numeric_boundary(raw, s_off, e_off)
        if bnd_err:
            return raw[s_off:e_off], base_lr, bnd_err
        refined_lr = base_lr
        if can_refine_lines:
            l_start = int(chunk["line_start"]) + raw[:s_off].count("\n")
            l_end = int(chunk["line_start"]) + raw[: max(s_off, e_off - 1)].count("\n")
            refined_lr = f"L{l_start}-L{l_end}"
        return raw[s_off:e_off], refined_lr, None

    return anc, base_lr, f"ERR_ANCHOR_NOT_FOUND: quote_anchor '{anc[:60]}' not found in {chunk['evidence_id']} ({chunk['rel_path']} {chunk['locator']})"


def _coerce_text_field(val: Any) -> Tuple[str, Optional[str]]:
    """Safely convert string or list-of-strings to clean string; return (text, optional_warning)."""
    if val is None:
        return "", None
    if isinstance(val, str):
        return val.strip(), None
    if isinstance(val, list):
        parts = [str(x).strip() for x in val if x is not None and str(x).strip()]
        return "; ".join(parts), "coerced_list_to_string"
    return str(val).strip(), "coerced_non_string"


def _resolve_citations(
    answers: List[Dict[str, Any]],
    chunks_by_eid: Dict[str, Dict[str, Any]],
    files_by_rel: Dict[str, Dict[str, Any]],
    questions_by_id: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Expand `evidence[]` into authoritative `citations[]` while safely normalizing draft types."""
    resolved: List[Dict[str, Any]] = []
    draft_warnings: List[str] = []

    for idx_a, raw_a in enumerate(answers):
        if not isinstance(raw_a, dict):
            draft_warnings.append(f"answer[{idx_a}] is not a JSON object; skipped")
            continue
        ans = json.loads(json.dumps(raw_a))
        qid = str(ans.get("question_id") or "").strip()
        if not ans.get("question") and qid in questions_by_id:
            ans["question"] = questions_by_id[qid].get("question", "")
        if "answer_summary" in ans and not isinstance(ans["answer_summary"], str):
            ans["answer_summary"], _ = _coerce_text_field(ans["answer_summary"])
        ug = ans.get("uncertainty_and_gaps")
        if not isinstance(ug, dict):
            ug = {"missing_evidence": None, "searched_scope": [], "blocked_files": [], "recovery_action": None}
        else:
            ug = dict(ug)
            if ug.get("missing_evidence") is not None and not isinstance(ug["missing_evidence"], str):
                ug["missing_evidence"], _ = _coerce_text_field(ug["missing_evidence"])
            if ug.get("recovery_action") is not None and not isinstance(ug["recovery_action"], str):
                ug["recovery_action"], _ = _coerce_text_field(ug["recovery_action"])
            if isinstance(ug.get("searched_scope"), str):
                ug["searched_scope"] = [ug["searched_scope"]] if ug["searched_scope"].strip() else []
            elif not isinstance(ug.get("searched_scope"), list):
                ug["searched_scope"] = []
            if isinstance(ug.get("blocked_files"), str):
                ug["blocked_files"] = [ug["blocked_files"]] if ug["blocked_files"].strip() else []
            elif not isinstance(ug.get("blocked_files"), list):
                ug["blocked_files"] = []
        ans["uncertainty_and_gaps"] = ug

        raw_claims = ans.get("claims")
        if not isinstance(raw_claims, list):
            raw_claims = []
            ans["claims"] = raw_claims

        clean_claims: List[Dict[str, Any]] = []
        for idx_cl, cl in enumerate(raw_claims):
            if not isinstance(cl, dict):
                draft_warnings.append(f"{qid}/claim[{idx_cl}] is not an object")
                continue
            if not cl.get("support_status"):
                cl["support_status"] = ans.get("support_status")

            built_cits: List[Dict[str, Any]] = []
            ev_list = cl.get("evidence") if isinstance(cl.get("evidence"), list) else []
            for ev_ref in ev_list:
                if not isinstance(ev_ref, dict):
                    built_cits.append({"resolution_error": "ERR_MALFORMED_EVIDENCE_REF: expected JSON object"})
                    continue
                eid = str(ev_ref.get("evidence_id") or "").strip()
                role = str(ev_ref.get("citation_role") or ev_ref.get("role") or "primary_evidence").strip()
                anchor = ev_ref.get("quote_anchor")
                if eid not in chunks_by_eid:
                    built_cits.append({
                        "evidence_id": eid,
                        "citation_role": role,
                        "resolution_error": f"ERR_UNKNOWN_EVIDENCE_ID: '{eid}' not found in evidence_index.json",
                    })
                    continue
                ch = chunks_by_eid[eid]
                quote_txt, ref_lr, err = _locate_anchor_in_chunk(ch, anchor)
                loc = ch["locator"]
                ch_kind = str(ch.get("detected_kind") or "").lower()
                # ONLY update text locator when text line_range was narrowed (NEVER overwrite XLSX/PDF/DOCX locator!)
                if ch_kind in _TEXT_LINE_KINDS and ref_lr and ref_lr != ch.get("line_range"):
                    sec = ch.get("section")
                    sec_prefix = f"section:{sec}, " if sec else ""
                    loc = f"{sec_prefix}lines:{ref_lr}"
                built_cits.append({
                    "evidence_id": eid,
                    "file_path": ch["rel_path"],
                    "sha256_prefix": ch.get("sha256_prefix"),
                    "version_label": ch.get("version_label"),
                    "version_status": ch.get("version_status"),
                    "citation_role": role,
                    "page": ch.get("page"),
                    "section": ch.get("section"),
                    "paragraph_index": ch.get("paragraph_index"),
                    "line_range": ref_lr,
                    "sheet_name": ch.get("sheet_name"),
                    "row_number": ch.get("row_number"),
                    "cell_range": ch.get("cell_range"),
                    "ocr_derived": bool(ch.get("ocr_derived", False)),
                    "approximate_page_mapping": bool(ch.get("approximate_page_mapping", False)),
                    "locator": loc,
                    "verbatim_quote": quote_txt,
                    "resolution_error": err,
                })

            cit_list = cl.get("citations") if isinstance(cl.get("citations"), list) else []
            for cit in cit_list:
                if not isinstance(cit, dict):
                    built_cits.append({"resolution_error": "ERR_MALFORMED_CITATION: expected JSON object"})
                    continue
                c = dict(cit)
                fp = c.get("file_path") or c.get("rel_path") or ""
                c["file_path"] = fp
                if fp in files_by_rel:
                    frec = files_by_rel[fp]
                    c.setdefault("sha256_prefix", (frec.get("sha256") or "")[:12])
                    c.setdefault("version_status", frec.get("version_status"))
                    if c.get("version_label") is None:
                        c["version_label"] = frec.get("version_label")
                c.setdefault("citation_role", "primary_evidence")
                built_cits.append(c)

            cl["citations"] = built_cits
            clean_claims.append(cl)
        ans["claims"] = clean_claims
        resolved.append(ans)
    return resolved, draft_warnings


def render_qa_report(case_id: str, answers: List[Dict[str, Any]], inv: Dict[str, Any], exc_doc: Dict[str, Any], status: str, vreport: Optional[Dict[str, Any]]) -> str:
    lines: List[str] = [
        f"# Research Knowledge Base Grounded QA Report (v2.0.1) — `{case_id}`",
        "",
        f"- **Status**: `{status}`" + (f" | **Verification**: `{vreport['passed_gates']}/{vreport['total_gates']} (pass={vreport['overall_pass']}, verified_citations={vreport['verified_citations']}/{vreport['total_citations']})`" if vreport else ""),
        f"- **Corpus Files**: {inv.get('total_discovered', 0)} | **Evidence Units**: {inv.get('total_chunks_indexed', 0)} | **Questions Answered**: {len(answers)}",
    ]
    if vreport and not vreport["overall_pass"]:
        lines.append("\n> **WARNING — VERIFICATION INCOMPLETE**: One or more verification gates failed; see `citation_verification.json` for exact issues.")
    lines.append("\n## 1. Grounded Answers with Authoritative Version & Coordinate Back-Links")
    for ans in answers:
        lines.append(f"\n### {ans.get('question_id')}: {ans.get('question')}")
        lines.append(f"- **Support Status**: `{ans.get('support_status')}`")
        lines.append(f"- **Answer**: {ans.get('answer_summary')}")
        if ans.get("version_notes"):
            lines.append(f"- **Version Notes**: {ans['version_notes']}")
        for cl in ans.get("claims") or []:
            lines.append(f"- **Claim `{cl.get('claim_id')}`** (`{cl.get('support_status')}`): {cl.get('claim_text')}")
            for cit in cl.get("citations") or []:
                lines.append(
                    f"  - Citation (`{cit.get('citation_role')}`, `{cit.get('evidence_id', 'explicit')}`): "
                    f"`{cit.get('file_path')}` | version=`{cit.get('version_label')}` (`{cit.get('version_status')}`) | "
                    f"sha256=`{cit.get('sha256_prefix')}` | coord=`{cit.get('locator')}`"
                )
                lines.append(f"    > \"{cit.get('verbatim_quote')}\"")
        ug = ans.get("uncertainty_and_gaps") or {}
        if ug.get("missing_evidence") or ug.get("blocked_files") or ug.get("recovery_action"):
            lines.append(f"- **Uncertainty / Gaps**: missing=`{ug.get('missing_evidence')}` | blocked=`{ug.get('blocked_files')}` | searched_scope=`{ug.get('searched_scope')}` | recovery=`{ug.get('recovery_action')}`")

    lines.append("\n## 2. Corpus Exceptions & Recovery")
    if not exc_doc.get("exceptions"):
        lines.append("- No corpus exceptions detected.")
    else:
        for ex in exc_doc["exceptions"]:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> **Recovery**: {ex['recovery_action']}")

    lines.append("\n## 3. Independent Replay Verification\n```bash\npython3 replay_qa.py --output-dir . --input-dir /input\n```")
    return "\n".join(lines) + "\n"


def finalize_and_verify(work_dir: pathlib.Path, output_dir: pathlib.Path, answers_path: pathlib.Path) -> Dict[str, Any]:
    op_log = output_dir / "operation_log.jsonl"
    state = json.loads((work_dir / "kb_state.json").read_text(encoding="utf-8"))
    inv = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    ev_index = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    lin_doc = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))

    raw_ans = json.loads(answers_path.read_text(encoding="utf-8"))
    raw_list: List[Dict[str, Any]] = raw_ans.get("answers") if isinstance(raw_ans, dict) else raw_ans
    if not isinstance(raw_list, list):
        raise ValueError("grounded_answers.json must contain an 'answers' list")

    contract = state.get("contract") or {}
    questions_list = contract.get("questions") or []
    questions_by_id = {q["question_id"]: q for q in questions_list}

    files_by_rel = {f["rel_path"]: f for f in inv.get("files", [])}
    chunks_by_eid = {c["evidence_id"]: c for c in ev_index.get("chunks", []) if c.get("evidence_id")}
    answers, draft_warnings = _resolve_citations(raw_list, chunks_by_eid, files_by_rel, questions_by_id)

    # Filter protected core keys from custom contract_field_values (fixes B-P0-06!)
    raw_custom_cf = (raw_ans.get("contract_field_values") or raw_ans.get("contract_field_overrides") or {}) if isinstance(raw_ans, dict) else {}
    custom_cf: Dict[str, Any] = {}
    rejected_cf_keys: List[str] = []
    if isinstance(raw_custom_cf, dict):
        for k, v in raw_custom_cf.items():
            if k in _PROTECTED_SYSTEM_KEYS or k.lower() in ("qa_answers", "qa_responses", "responses"):
                rejected_cf_keys.append(k)
            else:
                custom_cf[k] = v

    # Determine eligibility for 'completed' (NEVER 'completed' on blocking errors, blocked answers, 0 indexed chunks, 0 answers, or rejected overrides!)
    has_blocking = any(e.get("severity") in ("error", "critical") for e in exc_doc.get("exceptions", []))
    has_blocked_ans = any(a.get("support_status") == "blocked_by_access_or_format" for a in answers)
    zero_indexed = inv.get("total_chunks_indexed", 0) == 0
    zero_questions_or_answers = (len(questions_list) == 0 or len(answers) == 0)
    eligible_for_completed = not (has_blocking or has_blocked_ans or zero_indexed or zero_questions_or_answers or bool(rejected_cf_keys))

    contract_fields = contract.get("output_contract_fields") or []

    # ALWAYS write provisional result.json with status='partial' BEFORE verification (fixes B-P0-07!)
    uncertainty_list = [
        {"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]}
        for ex in exc_doc.get("exceptions", [])
    ] + (list(raw_ans.get("additional_uncertainty") or []) if isinstance(raw_ans, dict) else [])
    for rk in rejected_cf_keys:
        uncertainty_list.append({"code": "ERR_PROTECTED_FIELD_OVERWRITE", "path": "grounded_answers.json", "detail": f"Rejected attempt to overwrite core/derived result field '{rk}' via contract_field_values."})
    if zero_indexed:
        uncertainty_list.append({"code": "ZERO_INDEXED_EVIDENCE_UNITS", "path": "evidence_index.json", "detail": "Corpus produced zero indexable text chunks."})
    if zero_questions_or_answers:
        uncertainty_list.append({"code": "ZERO_QUESTIONS_OR_ANSWERS", "path": "qa_answers.json", "detail": "Zero discovered questions or answers; manual workorder verification recommended."})
    for dw in draft_warnings:
        uncertainty_list.append({"code": "DRAFT_SCHEMA_WARNING", "path": "grounded_answers.json", "detail": dw})

    result: Dict[str, Any] = {
        "case_id": state["case_id"],
        "status": "partial",
        "stage": "stage4_verifying",
        "finalized_at": utc_now_iso(),
        "summary": {
            "total_files_discovered": inv.get("total_discovered", 0),
            "total_chunks_indexed": inv.get("total_chunks_indexed", 0),
            "logical_documents": len(lin_doc.get("documents", [])),
            "questions_discovered": len(questions_list),
            "questions_answered": len(answers),
            "exceptions_count": len(exc_doc.get("exceptions", [])),
            "status_breakdown": {
                st: sum(1 for a in answers if a.get("support_status") == st)
                for st in sorted({a.get("support_status", "unknown") for a in answers})
            },
        },
        "answers": answers,
        "artifacts": {
            "corpus_inventory": "corpus_inventory.json",
            "metadata_catalog_csv": "metadata_catalog.csv",
            "directory_tree": "directory_tree.txt",
            "sha256sums": "SHA256SUMS.txt",
            "version_lineage": "version_lineage.json",
            "evidence_index": "evidence_index.json",
            "retrieval_candidates": "retrieval_candidates.json",
            "retrieval_trace": "retrieval_trace.jsonl",
            "kb_contract_snapshot": "kb_contract_snapshot.json",
            "qa_answers": "qa_answers.json",
            "qa_report": "qa_report.md",
            "citation_verification": "citation_verification.json",
            "exceptions_and_recovery": "exceptions_and_recovery.json",
            "operation_log": "operation_log.jsonl",
            "replay_verifier": "replay_qa.py",
        },
        "sources": [f["rel_path"] for f in inv.get("files", [])],
        "uncertainty": uncertainty_list,
        "change_records": [{"event": "qa_finalized", "answers": len(answers), "evidence_units": inv.get("total_chunks_indexed", 0)}],
    }

    # Bind ALL declared output_contract fields cleanly (NEVER overwriting protected keys!)
    for cf in contract_fields:
        if cf in custom_cf and cf not in _PROTECTED_SYSTEM_KEYS:
            result[cf] = custom_cf[cf]
        elif cf not in result:
            low = cf.lower()
            if low in ("summary", "qa_summary", "kb_summary"):
                result[cf] = result["summary"]
            elif low in ("answers", "qa_answers", "qa_responses", "responses"):
                result[cf] = answers
            elif low in ("inventory", "corpus_inventory", "files"):
                result[cf] = inv["files"]
            elif low in ("version_lineage", "lineage"):
                result[cf] = lin_doc
            elif low in ("exceptions", "exceptions_and_recovery"):
                result[cf] = exc_doc["exceptions"]
    for k, v in custom_cf.items():
        if k not in _PROTECTED_SYSTEM_KEYS:
            result[k] = v

    write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v2", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": "partial", "answer_count": len(answers), "answers": answers})
    write_text_atomic(output_dir / "qa_report.md", render_qa_report(state["case_id"], answers, inv, exc_doc, "partial", None))
    write_json_atomic(output_dir / "result.json", result)

    # Run Strict 8-Gate Verifier BEFORE locking final status!
    input_dir = pathlib.Path(state["input_dir"])
    vreport = verify_qa_bundle(
        output_dir,
        input_dir if input_dir.is_dir() else None,
        expected_contract_fields=contract_fields,
    )

    final_status = "completed" if (vreport["overall_pass"] and eligible_for_completed) else "partial"
    result["status"] = final_status
    result["stage"] = "stage4_finalized_and_verified"
    result["verification"] = {
        "overall_pass": vreport["overall_pass"],
        "passed_gates": vreport["passed_gates"],
        "total_gates": vreport["total_gates"],
        "verified_citations": vreport.get("verified_citations", 0),
        "total_citations": vreport.get("total_citations", 0),
    }
    if not vreport["overall_pass"]:
        result["uncertainty"].append({"code": "VERIFICATION_GATES_FAILED", "path": "citation_verification.json", "detail": f"Passed {vreport['passed_gates']}/{vreport['total_gates']} gates."})

    write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v2", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": final_status, "answer_count": len(answers), "answers": answers})
    write_json_atomic(output_dir / "result.json", result)

    # Re-run verifier on locked final result so citation_verification.json == independent replay_qa.py 100%!
    vreport_final = verify_qa_bundle(
        output_dir,
        input_dir if input_dir.is_dir() else None,
        expected_contract_fields=contract_fields,
    )
    if not vreport_final["overall_pass"] and result["status"] == "completed":
        result["status"] = "partial"
        result["verification"] = {
            "overall_pass": vreport_final["overall_pass"],
            "passed_gates": vreport_final["passed_gates"],
            "total_gates": vreport_final["total_gates"],
            "verified_citations": vreport_final.get("verified_citations", 0),
            "total_citations": vreport_final.get("total_citations", 0),
        }
        write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v2", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": "partial", "answer_count": len(answers), "answers": answers})
        write_json_atomic(output_dir / "result.json", result)

    write_json_atomic(output_dir / "citation_verification.json", vreport_final)
    write_text_atomic(output_dir / "qa_report.md", render_qa_report(state["case_id"], answers, inv, exc_doc, result["status"], vreport_final))
    append_jsonl(op_log, {"event": "kb_stage4_verified", "overall_pass": vreport_final["overall_pass"], "final_status": result["status"], "verified_citations": vreport_final["verified_citations"], "total_citations": vreport_final["total_citations"]})
    vreport_final["final_status"] = result["status"]
    vreport_final["questions_answered"] = len(answers)
    vreport_final["questions_total"] = len(questions_list)
    return vreport_final


def main() -> int:
    ap = argparse.ArgumentParser(description="Research KB Grounded QA v2.0.1 — Stage 4 finalize & verify")
    ap.add_argument("--work", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--answers", default=None)
    args = ap.parse_args()

    work_dir = pathlib.Path(args.work)
    ans_path = pathlib.Path(args.answers) if args.answers else (work_dir / "grounded_answers.json")
    if not ans_path.is_file():
        print(json.dumps({"error": f"Answers file not found: {ans_path}"}), file=sys.stderr)
        return 2

    try:
        vreport = finalize_and_verify(work_dir, pathlib.Path(args.output), ans_path)
    except Exception as exc:
        print(json.dumps({"status": "partial", "overall_pass": False, "error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 2

    failed = [g for g in vreport["gates"] if not g["passed"]]
    print(json.dumps({
        "status": vreport.get("final_status"),
        "overall_pass": vreport["overall_pass"],
        "passed_gates": f"{vreport['passed_gates']}/{vreport['total_gates']}",
        "verified_citations": f"{vreport['verified_citations']}/{vreport['total_citations']}",
        "questions_answered": vreport.get("questions_answered"),
        "questions_total": vreport.get("questions_total"),
        "failed_gates": [{"gate": g["gate"], "issues": g["issues"]} for g in failed],
    }, ensure_ascii=False, indent=2))
    return 0 if vreport["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
