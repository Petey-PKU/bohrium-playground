#!/usr/bin/env python3
"""Standalone 8-Gate Citation Back-Link, Coordinate & Version-Hygiene Verifier for challenge-80dd5ddc.

Can be executed independently by any reviewer inside /app/output:
    python3 replay_qa.py --output-dir . --input-dir /input
(If --input-dir is omitted, verifies against evidence_index.json and corpus_inventory.json.)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import unicodedata
from typing import Any, Dict, List, Optional

VALID_SUPPORT_STATUSES = {
    "supported",
    "partially_supported",
    "conflicting_evidence",
    "insufficient_or_absent",
    "blocked_by_access_or_format",
}


def _norm(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", s).strip()


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _parse_line_range(lr: Optional[str]) -> Optional[tuple[int, int]]:
    if not lr:
        return None
    m = re.search(r"L?(\d+)\s*[-–]\s*L?(\d+)", str(lr))
    if m:
        return int(m.group(1)), int(m.group(2))
    m2 = re.search(r"L?(\d+)", str(lr))
    if m2:
        v = int(m2.group(1))
        return v, v
    return None


def verify_qa_bundle(output_dir: pathlib.Path, input_dir: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    gates: List[Dict[str, Any]] = []

    def add_gate(name: str, passed: bool, detail: str, issues: Optional[List[str]] = None) -> None:
        gates.append({"gate": name, "passed": passed, "detail": detail, "issues": issues or []})

    # Gate 1: Required artifacts exist
    req_files = [
        "result.json",
        "qa_answers.json",
        "qa_report.md",
        "corpus_inventory.json",
        "version_lineage.json",
        "evidence_index.json",
        "retrieval_candidates.json",
        "retrieval_trace.jsonl",
        "exceptions_and_recovery.json",
        "operation_log.jsonl",
    ]
    missing = [f for f in req_files if not (output_dir / f).is_file()]
    add_gate(
        "G1_required_artifacts",
        len(missing) == 0,
        f"{len(req_files) - len(missing)}/{len(req_files)} required artifacts present",
        [f"Missing artifact: {m}" for m in missing],
    )
    if missing:
        return {"overall_pass": False, "passed_gates": 0, "total_gates": len(gates), "gates": gates}

    inv = json.loads((output_dir / "corpus_inventory.json").read_text(encoding="utf-8"))
    lineage = json.loads((output_dir / "version_lineage.json").read_text(encoding="utf-8"))
    ev_index = json.loads((output_dir / "evidence_index.json").read_text(encoding="utf-8"))
    ret_cands = json.loads((output_dir / "retrieval_candidates.json").read_text(encoding="utf-8"))
    exc_doc = json.loads((output_dir / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
    qa_doc = json.loads((output_dir / "qa_answers.json").read_text(encoding="utf-8"))
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))

    files = inv.get("files", [])
    files_by_rel = {f["rel_path"]: f for f in files}
    files_by_id = {f["file_id"]: f for f in files}
    chunks_by_rel: Dict[str, List[Dict[str, Any]]] = {}
    for ch in ev_index.get("chunks", []):
        chunks_by_rel.setdefault(ch["rel_path"], []).append(ch)

    # Gate 2: Corpus coverage & zero silent skip
    g2_issues: List[str] = []
    if len(files) != inv.get("total_discovered", len(files)):
        g2_issues.append(f"total_discovered={inv.get('total_discovered')} != len(files)={len(files)}")
    unreadable = [f for f in files if not f.get("readable")]
    exc_list = exc_doc.get("exceptions", [])
    if unreadable and not any(e.get("error_code") in ("ERR_PERMISSION_DENIED", "ERR_BROKEN_SYMLINK", "ERR_IO_READ") for e in exc_list):
        g2_issues.append("Unreadable files exist in corpus_inventory without matching exception records.")
    add_gate(
        "G2_corpus_coverage_zero_silent_drop",
        len(g2_issues) == 0,
        f"files={len(files)}, chunks={len(ev_index.get('chunks', []))}, exceptions={len(exc_list)}",
        g2_issues,
    )

    # Gate 3: Question completeness & valid 5-tier status
    answers = qa_doc.get("answers", [])
    expected_qids = [r["question_id"] for r in ret_cands.get("retrievals", [])]
    answered_qids = [a.get("question_id") for a in answers]
    g3_issues: List[str] = []
    for eq in expected_qids:
        if eq not in answered_qids:
            g3_issues.append(f"Question '{eq}' has no answer entry in qa_answers.json")
    for ans in answers:
        st = ans.get("support_status")
        if st not in VALID_SUPPORT_STATUSES:
            g3_issues.append(f"Question '{ans.get('question_id')}' has invalid support_status '{st}'")
        if not (ans.get("answer_summary") or "").strip():
            g3_issues.append(f"Question '{ans.get('question_id')}' has empty answer_summary")
    add_gate(
        "G3_question_completeness_and_taxonomy",
        len(g3_issues) == 0,
        f"answered={len(answers)} (expected>={len(expected_qids)})",
        g3_issues,
    )

    # Gate 4: Programmatic Verbatim Quote & Coordinate Back-Link Verification
    g4_issues: List[str] = []
    total_citations = 0
    verified_citations = 0
    sha_cache: Dict[str, str] = {}
    raw_lines_cache: Dict[str, List[str]] = {}

    for ans in answers:
        qid = ans.get("question_id", "?")
        for claim in ans.get("claims") or []:
            cid = claim.get("claim_id", "?")
            for idx_c, cit in enumerate(claim.get("citations") or [], 1):
                total_citations += 1
                fpath = cit.get("file_path") or cit.get("rel_path") or ""
                quote = (cit.get("verbatim_quote") or "").strip()
                if fpath not in files_by_rel:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: cited file_path '{fpath}' does not exist in corpus_inventory")
                    continue
                if not quote or len(quote) < 4:
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: verbatim_quote is empty or too short (<4 chars)")
                    continue

                frec = files_by_rel[fpath]
                if not frec.get("readable"):
                    g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: cited file '{fpath}' is unreadable — cannot quote its content")
                    continue

                # Optional raw disk SHA-256 verification when input_dir is available
                if input_dir is not None:
                    disk_path = input_dir / fpath
                    if not disk_path.is_file():
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: disk file missing at {disk_path}")
                        continue
                    if fpath not in sha_cache:
                        sha_cache[fpath] = _sha256_file(disk_path)
                    if frec.get("sha256") and sha_cache[fpath] != frec["sha256"]:
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: SHA-256 mismatch on disk for '{fpath}'")
                        continue
                    if cit.get("sha256_prefix") and not sha_cache[fpath].startswith(str(cit["sha256_prefix"])):
                        g4_issues.append(f"{qid}/{cid}/cit#{idx_c}: claimed sha256_prefix '{cit['sha256_prefix']}' != actual '{sha_cache[fpath][:12]}'")
                        continue

                norm_q = _norm(quote)
                fchunks = chunks_by_rel.get(fpath, [])
                matched_chunk = None
                coord_ok = False

                # Check claimed page/paragraph/line coordinate first
                claimed_page = cit.get("page")
                claimed_para = cit.get("paragraph_index")
                claimed_lr = _parse_line_range(cit.get("line_range"))

                for ch in fchunks:
                    if norm_q in _norm(ch.get("text", "")):
                        matched_chunk = ch
                        page_match = (claimed_page is None) or (ch.get("page") == claimed_page)
                        para_match = (claimed_para is None) or (ch.get("paragraph_index") == claimed_para)
                        lr_match = True
                        if claimed_lr and ch.get("line_range"):
                            ch_lr = _parse_line_range(ch["line_range"])
                            if ch_lr:
                                # Allow overlap between claimed line range and chunk line range
                                lr_match = not (claimed_lr[1] < ch_lr[0] or claimed_lr[0] > ch_lr[1])
                        if page_match and para_match and lr_match:
                            coord_ok = True
                            break

                # Fallback check against raw text file lines if quote spans paragraph boundary
                if not coord_ok and input_dir is not None and frec.get("sniff", {}).get("detected_kind") in ("text", "markdown", "json", "csv", "tsv", "yaml", "bibtex", "latex", "html", "xml"):
                    disk_path = input_dir / fpath
                    if fpath not in raw_lines_cache:
                        raw_lines_cache[fpath] = disk_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    raw_lines = raw_lines_cache[fpath]
                    if claimed_lr:
                        s_i = max(0, claimed_lr[0] - 2)
                        e_i = min(len(raw_lines), claimed_lr[1] + 1)
                        window = _norm("\n".join(raw_lines[s_i:e_i]))
                        if norm_q in window:
                            coord_ok = True
                    if not coord_ok and norm_q in _norm("\n".join(raw_lines)):
                        matched_chunk = {"locator": "raw_file_other_lines"}

                if coord_ok:
                    verified_citations += 1
                elif matched_chunk is not None:
                    g4_issues.append(
                        f"{qid}/{cid}/cit#{idx_c}: COORD_MISMATCH for '{fpath}' — quote found at ({matched_chunk.get('locator')}) "
                        f"but claimed page={claimed_page}, para={claimed_para}, line_range={cit.get('line_range')}"
                    )
                else:
                    g4_issues.append(
                        f"{qid}/{cid}/cit#{idx_c}: QUOTE_NOT_FOUND in '{fpath}' — verbatim_quote '{quote[:80]}...' does not exist in source!"
                    )

    add_gate(
        "G4_verbatim_quote_and_coordinate_backlink",
        len(g4_issues) == 0,
        f"verified={verified_citations}/{total_citations} citations verbatim against source coordinates",
        g4_issues,
    )

    # Gate 5: Version Hygiene (never cite superseded/draft as unflagged primary_evidence)
    g5_issues: List[str] = []
    for ans in answers:
        qid = ans.get("question_id", "?")
        ans_status = ans.get("support_status")
        for claim in ans.get("claims") or []:
            cid = claim.get("claim_id", "?")
            for idx_c, cit in enumerate(claim.get("citations") or [], 1):
                fpath = cit.get("file_path") or ""
                if fpath not in files_by_rel:
                    continue
                frec = files_by_rel[fpath]
                vs = frec.get("version_status")
                role = cit.get("citation_role") or "primary_evidence"
                if vs in ("superseded", "draft_or_preprint") and role == "primary_evidence" and ans_status != "conflicting_evidence":
                    sup_id = frec.get("superseded_by")
                    sup_path = files_by_id[sup_id]["rel_path"] if sup_id in files_by_id else sup_id
                    g5_issues.append(
                        f"{qid}/{cid}/cit#{idx_c}: Cited '{fpath}' ({vs}) as primary_evidence while superseded by '{sup_path}'. "
                        f"Cite the canonical version or set citation_role='historical_comparison'."
                    )
    add_gate(
        "G5_version_hygiene_no_unflagged_superseded",
        len(g5_issues) == 0,
        f"Checked {total_citations} citations against version_lineage.json",
        g5_issues,
    )

    # Gate 6: Abstention, Access-Block & Conflict Honesty
    g6_issues: List[str] = []
    for ans in answers:
        qid = ans.get("question_id", "?")
        st = ans.get("support_status")
        ug = ans.get("uncertainty_and_gaps") or {}
        all_cits = [c for cl in (ans.get("claims") or []) for c in (cl.get("citations") or [])]
        if st == "insufficient_or_absent":
            if not (ug.get("missing_evidence") or "").strip():
                g6_issues.append(f"{qid}: insufficient_or_absent must explain exact missing_evidence")
            if not (ug.get("searched_scope") or []):
                g6_issues.append(f"{qid}: insufficient_or_absent must list searched_scope")
        elif st == "blocked_by_access_or_format":
            if not (ug.get("blocked_files") or []):
                g6_issues.append(f"{qid}: blocked_by_access_or_format must name blocked_files")
            if not (ug.get("recovery_action") or "").strip():
                g6_issues.append(f"{qid}: blocked_by_access_or_format must specify recovery_action")
        elif st == "conflicting_evidence":
            distinct_files = {c.get("file_path") for c in all_cits if c.get("file_path")}
            if len(all_cits) < 2 and len(distinct_files) < 2:
                g6_issues.append(f"{qid}: conflicting_evidence should cite both conflicting sources/versions (>=2 citations)")
    add_gate(
        "G6_abstention_conflict_and_block_honesty",
        len(g6_issues) == 0,
        f"Validated uncertainty & abstention criteria across {len(answers)} answers",
        g6_issues,
    )

    # Gate 7: 1-to-1 Claim-to-Citation Mapping
    g7_issues: List[str] = []
    total_claims = 0
    for ans in answers:
        qid = ans.get("question_id", "?")
        st = ans.get("support_status")
        claims = ans.get("claims") or []
        if st in ("supported", "partially_supported", "conflicting_evidence") and not claims:
            g7_issues.append(f"{qid}: status='{st}' requires at least 1 atomic claim in claims[]")
        for cl in claims:
            total_claims += 1
            cst = cl.get("support_status") or st
            if cst in ("supported", "conflicting_evidence") and not (cl.get("citations") or []):
                g7_issues.append(f"{qid}/{cl.get('claim_id')}: supported claim has ZERO citations")
    add_gate(
        "G7_claim_to_citation_one_to_one",
        len(g7_issues) == 0,
        f"Checked {total_claims} atomic claims across {len(answers)} answers",
        g7_issues,
    )

    # Gate 8: Result Contract & case_id Validity
    g8_issues: List[str] = []
    if not result.get("case_id"):
        g8_issues.append("result.json missing case_id")
    if result.get("status") not in ("completed", "partial", "failed"):
        g8_issues.append(f"Invalid result.json status: {result.get('status')}")
    for rk in ("summary", "answers", "artifacts", "sources", "uncertainty", "change_records"):
        if rk not in result:
            g8_issues.append(f"result.json missing required key '{rk}'")
    add_gate(
        "G8_result_contract_conformance",
        len(g8_issues) == 0,
        f"case_id={result.get('case_id')}, status={result.get('status')}",
        g8_issues,
    )

    overall = all(g["passed"] for g in gates)
    return {
        "overall_pass": overall,
        "passed_gates": sum(1 for g in gates if g["passed"]),
        "total_gates": len(gates),
        "verified_citations": verified_citations,
        "total_citations": total_citations,
        "gates": gates,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Standalone 8-Gate QA Citation & Version-Hygiene Verifier")
    ap.add_argument("--output-dir", default=".", help="Output directory containing result.json & qa_answers.json")
    ap.add_argument("--input-dir", default=None, help="Optional input directory for raw disk SHA-256 & line re-verification")
    args = ap.parse_args()

    inp = pathlib.Path(args.input_dir) if args.input_dir else None
    report = verify_qa_bundle(pathlib.Path(args.output_dir), inp)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
