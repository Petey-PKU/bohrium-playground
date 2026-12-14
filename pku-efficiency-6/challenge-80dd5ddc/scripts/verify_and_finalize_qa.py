#!/usr/bin/env python3
"""Stage-2 Programmatic Citation Builder, Native Contract Projector & Integrated Verifier (v3.0).

Key v3.0 guarantees:
- Flexible, crash-proof draft parser: accepts shorthand `evidence: ["E0010"]`,
  `{"id": "E0010", "role": "historical"}`, ID-keyed answer objects, or full atomic `claims[]`;
  auto-generates missing `claim_id`, infers status where unambiguous, and preserves valid answers.
- Native `/input/case.json` output_contract is first-class authority: ZERO protected-key
  deadlocks on `summary`, `answers`, `responses`, `sources`, `verification`, etc.; supports
  nullable types, custom `native_result`, and strict closed schemas (`additionalProperties: false`).
- Optional `version_decisions` lets the agent resolve `fork_conflict` or document authority
  grounded in `task.md` / administrative notes before verification.
- Separates hard blocking integrity errors from advisory warnings, runs a single clean
  verification cycle without `verification` / `citation_verification.json` chicken-and-egg bugs.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from kb_common import append_jsonl, normalize_for_quote, utc_now_iso, write_json_atomic, write_text_atomic  # noqa: E402
from replay_qa import verify_qa_bundle  # noqa: E402

_TEXT_LINE_KINDS = {"text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"}

_ROLE_ALIASES = {
    "current": "primary_evidence",
    "primary": "primary_evidence",
    "supporting": "supporting_evidence",
    "support": "supporting_evidence",
    "historical": "historical_comparison",
    "history": "historical_comparison",
    "target": "historical_target",
    "historical_target": "historical_target",
    "side_a": "conflict_side_a",
    "side_b": "conflict_side_b",
    "conflict_a": "conflict_side_a",
    "conflict_b": "conflict_side_b",
    "admin": "admin_directive",
    "directive": "admin_directive",
}


def _norm_role(raw_role: Any) -> str:
    r = str(raw_role or "primary_evidence").strip()
    if not r:
        return "primary_evidence"
    return _ROLE_ALIASES.get(r.lower(), r)


def _check_numeric_boundary(raw: str, s_off: int, e_off: int) -> Optional[str]:
    """Reject quote_anchor that slices off a leading sign or digit from a number (e.g. '-740' -> '740')."""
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
    """Find whitespace-normalized match of `anc` inside `raw`, returning exact (s_off, e_off) in `raw`."""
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


def _locate_anchor_in_chunk(chunk: Dict[str, Any], anchor: Optional[str]) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    """Return (verbatim_quote, refined_line_range, error_or_None, warning_or_None)."""
    raw = chunk.get("raw_text") or chunk.get("text") or ""
    base_lr = chunk.get("line_range")
    kind = str(chunk.get("detected_kind") or "").lower()
    can_refine_lines = (kind in _TEXT_LINE_KINDS) and (chunk.get("line_start") is not None)

    if not anchor or not str(anchor).strip():
        return raw.strip(), base_lr, None, None

    anc = str(anchor).strip()
    occurrences: List[Tuple[int, int]] = []
    start = 0
    while True:
        idx = raw.find(anc, start)
        if idx == -1:
            break
        occurrences.append((idx, idx + len(anc)))
        start = idx + 1

    if len(occurrences) >= 1:
        s_off, e_off = occurrences[0]
        bnd_err = _check_numeric_boundary(raw, s_off, e_off)
        if bnd_err:
            return raw[s_off:e_off], base_lr, bnd_err, None
        refined_lr = base_lr
        if can_refine_lines:
            l_start = int(chunk["line_start"]) + raw[:s_off].count("\n")
            l_end = int(chunk["line_start"]) + raw[: max(s_off, e_off - 1)].count("\n")
            refined_lr = f"L{l_start}-L{l_end}"
        warn = (
            f"WARN_REPEATED_ANCHOR: '{anc[:40]}' occurred {len(occurrences)} times in {chunk['evidence_id']}; matched first occurrence cleanly."
            if len(occurrences) > 1
            else None
        )
        return raw[s_off:e_off], refined_lr, None, warn

    span = _normalized_span_in_raw(raw, anc)
    if span is not None:
        s_off, e_off = span
        bnd_err = _check_numeric_boundary(raw, s_off, e_off)
        if bnd_err:
            return raw[s_off:e_off], base_lr, bnd_err, None
        refined_lr = base_lr
        if can_refine_lines:
            l_start = int(chunk["line_start"]) + raw[:s_off].count("\n")
            l_end = int(chunk["line_start"]) + raw[: max(s_off, e_off - 1)].count("\n")
            refined_lr = f"L{l_start}-L{l_end}"
        return raw[s_off:e_off], refined_lr, None, None

    return anc, base_lr, f"ERR_ANCHOR_NOT_FOUND: quote_anchor '{anc[:60]}' not found in {chunk['evidence_id']} ({chunk['rel_path']} {chunk['locator']})", None


def _coerce_text_field(val: Any) -> Tuple[str, Optional[str]]:
    if val is None:
        return "", None
    if isinstance(val, str):
        return val.strip(), None
    if isinstance(val, list):
        parts = [str(x).strip() for x in val if x is not None and str(x).strip()]
        return "; ".join(parts), "coerced_list_to_string"
    return str(val).strip(), "coerced_non_string"


def _apply_version_decisions(
    decisions: Any,
    inv: Dict[str, Any],
    lin_doc: Dict[str, Any],
    ev_index: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Apply grounded version authority decisions (e.g. resolving fork_conflict from task.md)."""
    if not isinstance(decisions, list) or not decisions:
        return []
    files = inv.get("files") or []
    by_rel = {f["rel_path"]: f for f in files}
    by_id = {f["file_id"]: f for f in files}
    docs_by_id = {d["document_id"]: d for d in (lin_doc.get("documents") or [])}
    applied: List[Dict[str, Any]] = []

    for dec in decisions:
        if not isinstance(dec, dict):
            continue
        can_ref = str(dec.get("canonical_file") or dec.get("canonical_file_id") or dec.get("newer_file") or "").strip()
        target_rec = by_id.get(can_ref) or by_rel.get(can_ref)
        if not target_rec:
            continue
        doc_id = str(dec.get("document_id") or target_rec.get("document_id") or "").strip()
        doc = docs_by_id.get(doc_id)
        if not doc:
            continue
        can_fid = target_rec["file_id"]
        doc["canonical_file_id"] = can_fid
        doc["canonical_path"] = target_rec["rel_path"]
        doc["fork_conflict"] = False
        reason = str(dec.get("reason") or "workorder_adjudicated").strip()
        for m in doc.get("members") or []:
            mfid = m["file_id"]
            frec = by_id.get(mfid)
            if not frec:
                continue
            if mfid == can_fid:
                m["version_status"] = "canonical_current"
                m["superseded_by"] = None
                frec["version_status"] = "canonical_current"
                frec["superseded_by"] = None
                frec["canonical_file_id"] = can_fid
            elif frec.get("version_status") in ("fork_conflict", "canonical_current"):
                m["version_status"] = "superseded"
                m["superseded_by"] = can_fid
                frec["version_status"] = "superseded"
                frec["superseded_by"] = can_fid
                frec["canonical_file_id"] = can_fid
                doc.setdefault("edges", []).append({
                    "from_id": can_fid,
                    "to_id": mfid,
                    "relation": "administratively_supersedes",
                    "signals": [f"agent_version_decision:{reason[:80]}"],
                })
        applied.append({"document_id": doc_id, "canonical_file_id": can_fid, "canonical_path": target_rec["rel_path"], "reason": reason})

    if applied:
        for ch in ev_index.get("chunks") or []:
            frec = by_id.get(ch.get("file_id"))
            if frec:
                ch["version_status"] = frec.get("version_status")
                ch["superseded_by"] = frec.get("superseded_by")
    return applied


def _normalize_raw_answers_container(raw_ans: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Accept list, {"answers": [...]}, OR ID-keyed object {"Q1": {...}} cleanly."""
    warnings: List[str] = []
    if isinstance(raw_ans, list):
        return raw_ans, warnings
    if not isinstance(raw_ans, dict):
        raise ValueError("grounded_answers.json must be a JSON object or list of answers")
    ans_val = raw_ans.get("answers")
    if isinstance(ans_val, list):
        return ans_val, warnings
    if isinstance(ans_val, dict):
        out = []
        for k, v in ans_val.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("question_id", str(k))
                out.append(item)
            elif isinstance(v, str):
                out.append({"question_id": str(k), "answer_summary": v})
        warnings.append("Normalized ID-keyed answers object into answers[] list.")
        return out, warnings
    # Fallback: top-level dict keyed directly by Q1/Q2/...
    if all(isinstance(v, dict) for v in raw_ans.values()) and raw_ans:
        out = []
        for k, v in raw_ans.items():
            item = dict(v)
            item.setdefault("question_id", str(k))
            out.append(item)
        warnings.append("Normalized top-level ID-keyed object into answers[] list.")
        return out, warnings
    raise ValueError("grounded_answers.json must contain an 'answers' list or ID-keyed answers object")


def _infer_support_status(ans: Dict[str, Any], ug: Dict[str, Any], claims: List[Dict[str, Any]]) -> str:
    explicit = ans.get("support_status") or ans.get("status")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    all_cits = [c for cl in claims for c in (cl.get("citations") or []) if isinstance(c, dict)]
    roles = {str(c.get("citation_role") or "") for c in all_cits}
    if ug.get("blocked_files"):
        return "blocked_by_access_or_format"
    if "conflict_side_a" in roles or "conflict_side_b" in roles:
        return "conflicting_evidence"
    if all_cits and ug.get("missing_evidence"):
        return "partially_supported"
    if all_cits:
        return "supported"
    if ug.get("missing_evidence") or ug.get("searched_scope"):
        return "insufficient_or_absent"
    return "insufficient_or_absent"


def _resolve_citations(
    answers: List[Dict[str, Any]],
    chunks_by_eid: Dict[str, Dict[str, Any]],
    files_by_rel: Dict[str, Dict[str, Any]],
    questions_by_id: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Expand shorthand OR full `evidence[]`/`citations[]` into clean, deduplicated authoritative citations."""
    resolved: List[Dict[str, Any]] = []
    draft_warnings: List[str] = []

    def _expand_ev_ref(ev_ref: Any) -> Dict[str, Any]:
        # Support string shorthand: "E0010" -> {"evidence_id": "E0010"}!
        if isinstance(ev_ref, str):
            ev_ref = {"evidence_id": ev_ref.strip()}
        if not isinstance(ev_ref, dict):
            return {"resolution_error": "ERR_MALFORMED_EVIDENCE_REF: expected evidence_id string or object"}
        eid = str(ev_ref.get("evidence_id") or ev_ref.get("id") or ev_ref.get("eid") or "").strip()
        role = _norm_role(ev_ref.get("citation_role") or ev_ref.get("role"))
        anchor = ev_ref.get("quote_anchor") or ev_ref.get("anchor")
        if eid not in chunks_by_eid:
            return {
                "evidence_id": eid,
                "citation_role": role,
                "resolution_error": f"ERR_UNKNOWN_EVIDENCE_ID: '{eid}' not found in evidence_index.json",
            }
        ch = chunks_by_eid[eid]
        quote_txt, ref_lr, err, warn = _locate_anchor_in_chunk(ch, anchor)
        loc = ch["locator"]
        ch_kind = str(ch.get("detected_kind") or "").lower()
        if ch_kind in _TEXT_LINE_KINDS and ref_lr and ref_lr != ch.get("line_range"):
            sec = ch.get("section")
            sec_prefix = f"section:{sec}, " if sec else ""
            loc = f"{sec_prefix}lines:{ref_lr}"
        cit_obj: Dict[str, Any] = {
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
        }
        if err:
            cit_obj["resolution_error"] = err
        if warn:
            cit_obj["resolution_warning"] = warn
        return cit_obj

    for idx_a, raw_a in enumerate(answers):
        if not isinstance(raw_a, dict):
            draft_warnings.append(f"answer[{idx_a}] is not a JSON object; skipped")
            continue
        ans = json.loads(json.dumps(raw_a))
        qid = str(ans.get("question_id") or ans.get("id") or f"Q{idx_a + 1}").strip()
        ans["question_id"] = qid
        ans.pop("id", None)

        if not ans.get("question") and qid in questions_by_id:
            ans["question"] = questions_by_id[qid].get("question", "")
        elif not ans.get("question"):
            ans["question"] = qid

        # Accept `answer` shorthand alongside `answer_summary`
        if not ans.get("answer_summary") and ans.get("answer") is not None:
            ans["answer_summary"] = ans.pop("answer")
        if "answer_summary" in ans and not isinstance(ans["answer_summary"], str):
            ans["answer_summary"], _ = _coerce_text_field(ans["answer_summary"])
        ans.setdefault("answer_summary", "")

        # Normalize uncertainty_and_gaps + top-level shorthands (`missing`, `searched`, `blocked`, `recovery`)
        ug = ans.get("uncertainty_and_gaps")
        ug = dict(ug) if isinstance(ug, dict) else {"missing_evidence": None, "searched_scope": [], "blocked_files": [], "recovery_action": None}
        if not ug.get("missing_evidence") and ans.get("missing") is not None:
            ug["missing_evidence"] = ans.pop("missing")
        if not ug.get("missing_evidence") and ans.get("missing_evidence") is not None:
            ug["missing_evidence"] = ans.pop("missing_evidence")
        if not ug.get("searched_scope") and ans.get("searched") is not None:
            ug["searched_scope"] = ans.pop("searched")
        if not ug.get("searched_scope") and ans.get("searched_scope") is not None:
            ug["searched_scope"] = ans.pop("searched_scope")
        if not ug.get("blocked_files") and ans.get("blocked") is not None:
            ug["blocked_files"] = ans.pop("blocked")
        if not ug.get("blocked_files") and ans.get("blocked_files") is not None:
            ug["blocked_files"] = ans.pop("blocked_files")
        if not ug.get("recovery_action") and ans.get("recovery") is not None:
            ug["recovery_action"] = ans.pop("recovery")
        if not ug.get("recovery_action") and ans.get("recovery_action") is not None:
            ug["recovery_action"] = ans.pop("recovery_action")

        if ug.get("missing_evidence") is not None and not isinstance(ug["missing_evidence"], str):
            ug["missing_evidence"], _ = _coerce_text_field(ug["missing_evidence"])
        if ug.get("recovery_action") is not None and not isinstance(ug["recovery_action"], str):
            ug["recovery_action"], _ = _coerce_text_field(ug["recovery_action"])
        if isinstance(ug.get("searched_scope"), str):
            ug["searched_scope"] = [ug["searched_scope"].strip()] if ug["searched_scope"].strip() else []
        elif not isinstance(ug.get("searched_scope"), list):
            ug["searched_scope"] = []
        if isinstance(ug.get("blocked_files"), str):
            ug["blocked_files"] = [ug["blocked_files"].strip()] if ug["blocked_files"].strip() else []
        elif not isinstance(ug.get("blocked_files"), list):
            ug["blocked_files"] = []
        ug.setdefault("missing_evidence", None)
        ug.setdefault("recovery_action", None)
        ans["uncertainty_and_gaps"] = ug

        # Accept top-level `evidence` / `citations` shorthand when `claims` is omitted!
        raw_claims = ans.get("claims")
        if not isinstance(raw_claims, list) or not raw_claims:
            top_ev = ans.pop("evidence", None)
            top_cits = ans.pop("citations", None)
            if top_ev or top_cits:
                raw_claims = [{
                    "claim_id": f"{qid}-C1",
                    "claim_text": ans["answer_summary"] or qid,
                    "support_status": ans.get("support_status"),
                    "evidence": top_ev if isinstance(top_ev, list) else ([top_ev] if top_ev else []),
                    "citations": top_cits if isinstance(top_cits, list) else ([top_cits] if top_cits else []),
                }]
            else:
                raw_claims = []

        clean_claims: List[Dict[str, Any]] = []
        for idx_cl, cl_raw in enumerate(raw_claims, 1):
            if not isinstance(cl_raw, dict):
                draft_warnings.append(f"{qid}/claim[{idx_cl}] is not an object")
                continue
            cl = dict(cl_raw)
            if not str(cl.get("claim_id") or "").strip():
                cl["claim_id"] = f"{qid}-C{idx_cl}"
            if not str(cl.get("claim_text") or "").strip():
                cl["claim_text"] = str(cl.get("text") or cl.get("claim") or ans["answer_summary"] or "").strip()

            built_cits: List[Dict[str, Any]] = []
            ev_list = cl.pop("evidence", None)
            if isinstance(ev_list, str):
                ev_list = [ev_list]
            if isinstance(ev_list, list):
                for ev_ref in ev_list:
                    built_cits.append(_expand_ev_ref(ev_ref))

            cit_list = cl.get("citations") if isinstance(cl.get("citations"), list) else []
            for cit in cit_list:
                if isinstance(cit, str):
                    built_cits.append(_expand_ev_ref(cit))
                    continue
                if not isinstance(cit, dict):
                    built_cits.append({"resolution_error": "ERR_MALFORMED_CITATION: expected JSON object"})
                    continue
                # If caller put an evidence_id without verbatim_quote inside citations[], resolve it too!
                if (cit.get("evidence_id") or cit.get("id")) and not cit.get("verbatim_quote") and not cit.get("file_path"):
                    built_cits.append(_expand_ev_ref(cit))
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
                c["citation_role"] = _norm_role(c.get("citation_role") or c.get("role"))
                built_cits.append(c)

            cl["citations"] = built_cits
            clean_claims.append(cl)

        inferred_st = _infer_support_status(ans, ug, clean_claims)
        ans["support_status"] = inferred_st
        for cl in clean_claims:
            if not cl.get("support_status"):
                cl["support_status"] = inferred_st
        ans["claims"] = clean_claims
        resolved.append(ans)
    return resolved, draft_warnings


def render_qa_report(case_id: str, answers: List[Dict[str, Any]], inv: Dict[str, Any], exc_doc: Dict[str, Any], status: str, vreport: Optional[Dict[str, Any]]) -> str:
    lines: List[str] = [
        f"# Research Knowledge Base Grounded QA Report (v3.0) — `{case_id}`",
        "",
        f"- **Status**: `{status}`" + (f" | **Verification**: `{vreport['passed_gates']}/{vreport['total_gates']} (pass={vreport['overall_pass']}, verified_citations={vreport['verified_citations']}/{vreport['total_citations']}, warnings={len(vreport.get('warnings') or [])})`" if vreport else ""),
        f"- **Corpus Files**: {inv.get('total_discovered', 0)} | **Evidence Units**: {inv.get('total_chunks_indexed', 0)} | **Questions Answered**: {len(answers)}",
    ]
    if vreport and not vreport["overall_pass"]:
        lines.append("\n> **WARNING — VERIFICATION INCOMPLETE**: One or more hard verification gates failed; see `citation_verification.json`.")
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

    if vreport and vreport.get("warnings"):
        lines.append("\n## 2. Advisory Review Warnings")
        for w in vreport["warnings"]:
            lines.append(f"- {w}")

    lines.append("\n## 3. Corpus Exceptions & Recovery")
    if not exc_doc.get("exceptions"):
        lines.append("- No corpus exceptions detected.")
    else:
        for ex in exc_doc["exceptions"]:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> **Recovery**: {ex['recovery_action']}")

    lines.append("\n## 4. Independent Replay Verification\n```bash\npython3 replay_qa.py --output-dir . --input-dir /input\n```")
    return "\n".join(lines) + "\n"


def _assemble_native_result(
    state: Dict[str, Any],
    contract: Dict[str, Any],
    inv: Dict[str, Any],
    lin_doc: Dict[str, Any],
    exc_doc: Dict[str, Any],
    answers: List[Dict[str, Any]],
    uncertainty_list: List[Dict[str, Any]],
    custom_cf: Dict[str, Any],
    native_override: Optional[Dict[str, Any]],
    status_val: str,
    verif_summary: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build result.json with native output_contract as FIRST-CLASS authority (zero protected-key deadlocks!)."""
    add_props = bool(contract.get("additional_properties_allowed", True))
    all_props = contract.get("output_contract_all_properties") or contract.get("output_contract_fields") or []
    req_fields = contract.get("output_contract_fields") or []
    field_types = contract.get("output_contract_types") or {}

    status_breakdown = {
        st: sum(1 for a in answers if str(a.get("support_status") or "unknown") == st)
        for st in sorted({str(a.get("support_status") or "unknown") for a in answers})
    }
    default_summary = {
        "total_files_discovered": inv.get("total_discovered", 0),
        "total_chunks_indexed": inv.get("total_chunks_indexed", 0),
        "logical_documents": len(lin_doc.get("documents", [])),
        "questions_answered": len(answers),
        "exceptions_count": len(exc_doc.get("exceptions", [])),
        "status_breakdown": status_breakdown,
    }
    default_artifacts = {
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
    }

    if isinstance(native_override, dict):
        result = json.loads(json.dumps(native_override))
        if add_props or "case_id" in all_props or not all_props:
            result["case_id"] = state["case_id"]
        if "status" in result or add_props or "status" in all_props:
            if not isinstance(result.get("status"), str) or result.get("status") not in ("completed", "partial"):
                result["status"] = status_val
            elif status_val == "partial":
                result["status"] = "partial"
        if verif_summary is not None and ("verification" in all_props or (add_props and "verification" not in result)):
            result.setdefault("verification", verif_summary)
        if not add_props and all_props:
            allowed = set(all_props)
            result = {k: v for k, v in result.items() if k in allowed}
        return result

    result: Dict[str, Any] = {
        "case_id": state["case_id"],
        "status": status_val,
        "summary": default_summary,
        "answers": answers,
        "artifacts": default_artifacts,
        "sources": [f["rel_path"] for f in inv.get("files", [])],
        "uncertainty": uncertainty_list,
        "change_records": [{"event": "qa_finalized", "answers": len(answers), "evidence_units": inv.get("total_chunks_indexed", 0)}],
    }
    if verif_summary is not None:
        result["verification"] = verif_summary

    # Apply DeepSeek's native contract_field_values WITH AUTHORITY (including summary/responses/answers/sources/verification!)
    for k, v in custom_cf.items():
        if k == "case_id":
            continue  # preserve exact authoritative case_id silently!
        if k == "status" and status_val == "partial":
            continue  # never allow overriding forced partial into completed
        result[k] = v

    # Auto-bind any still-missing declared output_contract field where unambiguous & type-compatible
    for cf in req_fields:
        if cf in result:
            continue
        low = cf.lower()
        et = str(field_types.get(cf) or "").lower()
        if low in ("summary", "qa_summary", "kb_summary"):
            if et == "string":
                result[cf] = "; ".join(f"{a.get('question_id')}: {a.get('answer_summary')}" for a in answers[:6]) or "No answers generated."
            else:
                result[cf] = default_summary
        elif low in ("answers", "qa_answers", "qa_responses", "responses"):
            if et in ("object", "dict"):
                result[cf] = {str(a.get("question_id")): a for a in answers}
            else:
                result[cf] = answers
        elif low in ("inventory", "corpus_inventory", "files"):
            result[cf] = inv["files"]
        elif low in ("version_lineage", "lineage"):
            result[cf] = lin_doc
        elif low in ("exceptions", "exceptions_and_recovery"):
            result[cf] = exc_doc["exceptions"]
        elif low == "verification" and verif_summary is not None:
            result[cf] = verif_summary

    # Closed-schema projection (`additionalProperties: false`): emit ONLY declared contract properties!
    if not add_props and all_props:
        allowed = set(all_props)
        result = {k: v for k, v in result.items() if k in allowed}

    return result


def finalize_and_verify(work_dir: pathlib.Path, output_dir: pathlib.Path, answers_path: pathlib.Path) -> Dict[str, Any]:
    op_log = output_dir / "operation_log.jsonl"
    state = json.loads((work_dir / "kb_state.json").read_text(encoding="utf-8"))
    inv = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    ev_index = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    lin_doc = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))

    raw_ans = json.loads(answers_path.read_text(encoding="utf-8"))
    raw_list, container_warnings = _normalize_raw_answers_container(raw_ans)

    # Apply any grounded agent version_decisions (e.g. adjudicating fork_conflict from task.md) before resolving citations!
    vdec_applied: List[Dict[str, Any]] = []
    if isinstance(raw_ans, dict) and raw_ans.get("version_decisions"):
        vdec_applied = _apply_version_decisions(raw_ans["version_decisions"], inv, lin_doc, ev_index)
        if vdec_applied:
            write_json_atomic(output_dir / "corpus_inventory.json", inv)
            write_json_atomic(output_dir / "version_lineage.json", lin_doc)
            write_json_atomic(output_dir / "evidence_index.json", ev_index)

    contract = state.get("contract") or {}
    questions_list = contract.get("questions") or []
    questions_by_id = {q["question_id"]: q for q in questions_list}

    files_by_rel = {f["rel_path"]: f for f in inv.get("files", [])}
    chunks_by_eid = {c["evidence_id"]: c for c in ev_index.get("chunks", []) if c.get("evidence_id")}
    answers, draft_warnings = _resolve_citations(raw_list, chunks_by_eid, files_by_rel, questions_by_id)
    draft_warnings = container_warnings + draft_warnings

    raw_custom_cf = (raw_ans.get("contract_field_values") or raw_ans.get("contract_field_overrides") or {}) if isinstance(raw_ans, dict) else {}
    custom_cf: Dict[str, Any] = dict(raw_custom_cf) if isinstance(raw_custom_cf, dict) else {}
    native_override = raw_ans.get("native_result") if (isinstance(raw_ans, dict) and isinstance(raw_ans.get("native_result"), dict)) else None

    # Only reject truly mismatched case_id corruption (silently accept redundant matching case_id!)
    case_id_conflict = False
    for src_d in (custom_cf, native_override or {}):
        if "case_id" in src_d and src_d["case_id"] is not None and str(src_d["case_id"]) != str(state["case_id"]):
            case_id_conflict = True

    # Honest completion eligibility: based on ACTUAL QA workorder completion (NOT unrelated corpus exceptions or empty regex list when agent answered manually!)
    has_blocked_ans = any(a.get("support_status") == "blocked_by_access_or_format" for a in answers)
    zero_indexed = inv.get("total_chunks_indexed", 0) == 0
    zero_answers = len(answers) == 0
    eligible_for_completed = not (has_blocked_ans or zero_indexed or zero_answers or case_id_conflict)

    uncertainty_list = [
        {"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]}
        for ex in exc_doc.get("exceptions", [])
    ] + (list(raw_ans.get("additional_uncertainty") or []) if isinstance(raw_ans, dict) else [])
    if case_id_conflict:
        uncertainty_list.append({"code": "ERR_CASE_ID_MISMATCH", "path": "grounded_answers.json", "detail": f"Draft attempted to change case_id away from '{state['case_id']}'."})
    if zero_indexed:
        uncertainty_list.append({"code": "ZERO_INDEXED_EVIDENCE_UNITS", "path": "evidence_index.json", "detail": "Corpus produced zero indexable text chunks."})
    if zero_answers:
        uncertainty_list.append({"code": "ZERO_ANSWERS", "path": "qa_answers.json", "detail": "Zero answers supplied."})
    for dw in draft_warnings:
        uncertainty_list.append({"code": "DRAFT_SCHEMA_WARNING", "path": "grounded_answers.json", "detail": dw})

    contract_fields = contract.get("output_contract_fields") or []
    provisional_verif = {"overall_pass": False, "passed_gates": 0, "total_gates": 8, "verified_citations": 0, "total_citations": 0}
    provisional_result = _assemble_native_result(
        state, contract, inv, lin_doc, exc_doc, answers, uncertainty_list, custom_cf, native_override, "partial", provisional_verif
    )

    write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v3", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": "partial", "answer_count": len(answers), "version_decisions_applied": vdec_applied, "answers": answers})
    write_text_atomic(output_dir / "qa_report.md", render_qa_report(state["case_id"], answers, inv, exc_doc, "partial", None))
    write_json_atomic(output_dir / "result.json", provisional_result)

    # Pass 1: Verify against disk (skipping citation_verification.json chicken-and-egg before writing it!)
    input_dir = pathlib.Path(state["input_dir"])
    vreport = verify_qa_bundle(
        output_dir,
        input_dir if input_dir.is_dir() else None,
        expected_contract_fields=contract_fields,
        check_verification_file=False,
    )

    final_status = "completed" if (vreport["overall_pass"] and eligible_for_completed) else "partial"
    if not vreport["overall_pass"]:
        uncertainty_list.append({"code": "VERIFICATION_GATES_FAILED", "path": "citation_verification.json", "detail": f"Passed {vreport['passed_gates']}/{vreport['total_gates']} gates ({vreport.get('failed_gates')})."})

    verif_summary = {
        "overall_pass": vreport["overall_pass"],
        "passed_gates": vreport["passed_gates"],
        "total_gates": vreport["total_gates"],
        "verified_citations": vreport.get("verified_citations", 0),
        "total_citations": vreport.get("total_citations", 0),
        "warnings_count": len(vreport.get("warnings") or []),
    }
    final_result = _assemble_native_result(
        state, contract, inv, lin_doc, exc_doc, answers, uncertainty_list, custom_cf, native_override, final_status, verif_summary
    )
    write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v3", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": final_status, "answer_count": len(answers), "version_decisions_applied": vdec_applied, "answers": answers})
    write_json_atomic(output_dir / "result.json", final_result)
    write_json_atomic(output_dir / "citation_verification.json", vreport)

    # Final consistency check on locked result + citation_verification.json (ensures 100% parity with standalone replay_qa.py!)
    vreport_final = verify_qa_bundle(
        output_dir,
        input_dir if input_dir.is_dir() else None,
        expected_contract_fields=contract_fields,
        check_verification_file=True,
    )
    if vreport_final["overall_pass"] != vreport["overall_pass"] or (not vreport_final["overall_pass"] and final_status == "completed"):
        final_status = "completed" if (vreport_final["overall_pass"] and eligible_for_completed) else "partial"
        verif_summary = {
            "overall_pass": vreport_final["overall_pass"],
            "passed_gates": vreport_final["passed_gates"],
            "total_gates": vreport_final["total_gates"],
            "verified_citations": vreport_final.get("verified_citations", 0),
            "total_citations": vreport_final.get("total_citations", 0),
            "warnings_count": len(vreport_final.get("warnings") or []),
        }
        final_result = _assemble_native_result(
            state, contract, inv, lin_doc, exc_doc, answers, uncertainty_list, custom_cf, native_override, final_status, verif_summary
        )
        write_json_atomic(output_dir / "qa_answers.json", {"schema_version": "research-kb-grounded-qa/v3", "case_id": state["case_id"], "generated_at": utc_now_iso(), "status": final_status, "answer_count": len(answers), "version_decisions_applied": vdec_applied, "answers": answers})
        write_json_atomic(output_dir / "result.json", final_result)

    write_json_atomic(output_dir / "citation_verification.json", vreport_final)
    write_text_atomic(output_dir / "qa_report.md", render_qa_report(state["case_id"], answers, inv, exc_doc, final_status, vreport_final))
    append_jsonl(op_log, {"event": "kb_stage2_verified", "overall_pass": vreport_final["overall_pass"], "final_status": final_status, "verified_citations": vreport_final["verified_citations"], "total_citations": vreport_final["total_citations"], "warnings": len(vreport_final.get("warnings") or [])})
    vreport_final["final_status"] = final_status
    vreport_final["questions_answered"] = len(answers)
    vreport_final["compulsory_questions"] = sum(1 for q in questions_list if q.get("is_compulsory", True))
    return vreport_final


def main() -> int:
    ap = argparse.ArgumentParser(description="Research KB Grounded QA v3.0 — Stage 2 citation resolver & verifier")
    ap.add_argument("--work", required=True, help="Working directory containing kb_state.json and grounded_answers.json")
    ap.add_argument("--output", required=True, help="Output directory")
    ap.add_argument("--answers", default=None, help="Optional custom path to grounded_answers.json")
    args = ap.parse_args()

    work_dir = pathlib.Path(args.work).resolve()
    output_dir = pathlib.Path(args.output).resolve()
    answers_path = pathlib.Path(args.answers).resolve() if args.answers else (work_dir / "grounded_answers.json")
    if not answers_path.is_file():
        print(json.dumps({"error": f"Answers file not found: {answers_path}"}), file=sys.stderr)
        return 1
    try:
        report = finalize_and_verify(work_dir, output_dir, answers_path)
    except Exception as exc:
        print(json.dumps({"status": "partial", "overall_pass": False, "error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 1

    print(json.dumps({
        "overall_pass": report["overall_pass"],
        "final_status": report["final_status"],
        "passed_gates": report["passed_gates"],
        "total_gates": report["total_gates"],
        "verified_citations": report["verified_citations"],
        "total_citations": report["total_citations"],
        "questions_answered": report["questions_answered"],
        "failed_gates": report.get("failed_gates", []),
        "warnings": report.get("warnings", []),
    }, ensure_ascii=False, indent=2))
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
