#!/usr/bin/env python3
"""Self-contained evaluator for research-kb-grounded-qa v2.0 (B01-B10 + computed ablation).

Tests all 5 support statuses (including partially_supported!), all 10 negative controls
(B01-B10), 3-run deterministic reproducibility, and dynamically computed retrieval/
verification ablation metrics from actual generated outputs (zero hardcoded Skill numbers!).
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List

KIT_DIR = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = KIT_DIR.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from build_fixture import build_synthetic_kb, make_valid_pdf  # noqa: E402


def run_cmd(cmd: List[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(f"Command failed (rc={proc.returncode}, exp={expect_rc}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc


def run_naive_baseline_retrieval(corpus_dir: pathlib.Path, questions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute naive baseline retrieval metrics (no alias forwarding, no version ranking, no bilingual bridge)."""
    files_txt: Dict[str, str] = {}
    for p in corpus_dir.rglob("*"):
        if p.is_file() and p.name not in ("case.json", "task.md"):
            try:
                files_txt[p.relative_to(corpus_dir).as_posix()] = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                pass
    # Naive Q1 picks newer mtime / FINAL_v3!
    p_old = corpus_dir / "protocols" / "catalyst_protocol_FINAL_v3.md"
    p_new = corpus_dir / "protocols" / "protocol_update_feb.md"
    naive_q1_canonical = p_new.stat().st_mtime > p_old.stat().st_mtime
    # Naive Q2 (Chinese + alias legacy_alias_cat740) searches text only -> PDF not plain text & no alias forwarding!
    naive_b08_hit = any("legacy_alias_cat740" in txt and "148.6" in txt for txt in files_txt.values())
    return {
        "canonical_version_correct_q1": naive_q1_canonical,
        "cross_lingual_alias_pdf_hit_b08": naive_b08_hit,
        "xlsx_real_row_20_resolved_b09": "not_implemented_in_naive_baseline",
        "programmatic_citation_verification": "not_implemented_in_naive_baseline",
        "numeric_contradiction_caught_b01": "not_implemented_in_naive_baseline",
        "fork_conflict_separated_from_current": "not_implemented_in_naive_baseline",
    }


def evaluate_all() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="kb_qa_v2_eval_") as td:
        tmp = pathlib.Path(td)
        fx = build_synthetic_kb(tmp / "input_kb")
        corpus = fx["base"]
        locked = fx["locked"]
        try:
            work = tmp / "work"
            out = tmp / "out"
            t0 = time.perf_counter()

            # Stage 1: Audit, evidence_id coordinate index & 5-pool retrieval
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(corpus), "--work", str(work), "--output", str(out)])

            ret_doc = json.loads((out / "retrieval_candidates.json").read_text(encoding="utf-8"))
            ev_index = json.loads((out / "evidence_index.json").read_text(encoding="utf-8"))
            by_q = {r["question_id"]: r["retrieval"] for r in ret_doc["retrievals"]}

            # B07: Colliding id="Q1" across questions[] and searches[] MUST yield 7 distinct unique IDs!
            b07_unique_ids = len(ret_doc["retrievals"]) == 7 and len(by_q) == 7
            search_qid = next(r["question_id"] for r in ret_doc["retrievals"] if r["question_type"] == "searches")
            assert b07_unique_ids and search_qid != "Q1", f"B07 failed: qids={list(by_q.keys())}"

            # B08: Chinese + alias query ("legacy_alias_cat740 比表面积") MUST recall canonical PDF page 2!
            q2_hits = by_q["Q2"]["current_evidence"]
            b08_pass = any(h["rel_path"] == "papers/catalyst_char_2025.pdf" and h["page"] == 2 for h in q2_hits)
            assert b08_pass, f"B08 failed: q2_hits={q2_hits}"

            # Verify alias forwarding on searches Q1 ("archive_copy_alias.md") recalls canonical protocol_update_feb.md!
            assert any(h["rel_path"] == "protocols/protocol_update_feb.md" for h in by_q[search_qid]["current_evidence"])
            # Verify fork_conflict memos are in SEPARATE conflicting_evidence pool (NOT mixed into current_evidence!)
            assert len(by_q["Q3"]["conflicting_evidence"]) >= 2
            assert not any(h["version_status"] == "fork_conflict" for h in by_q["Q3"]["current_evidence"])

            # B09: XLSX row 20 with blank row gap MUST resolve real XML row_number=20 & sheet_name="CatalystRuns"!
            xlsx_chunk = next((c for c in ev_index["chunks"] if c["rel_path"] == "papers/samples_table.xlsx" and "91.4%" in c["raw_text"]), None)
            b09_pass = xlsx_chunk is not None and xlsx_chunk["row_number"] == 20 and xlsx_chunk["sheet_name"] == "CatalystRuns"
            assert b09_pass, f"B09 failed: xlsx_chunk={xlsx_chunk}"

            # Locate exact evidence_ids for streamlined v2.0 Stage-2 answers (no manual coordinate transcription!)
            eid_new_proto = next(c["evidence_id"] for c in ev_index["chunks"] if c["rel_path"] == "protocols/protocol_update_feb.md" and "740 °C" in c["raw_text"])
            eid_old_proto = next(c["evidence_id"] for c in ev_index["chunks"] if c["rel_path"] == "protocols/catalyst_protocol_FINAL_v3.md" and "650 °C" in c["raw_text"])
            eid_pdf_p2 = next(c["evidence_id"] for c in ev_index["chunks"] if c["rel_path"] == "papers/catalyst_char_2025.pdf" and c["page"] == 2)
            eid_alpha = next(c["evidence_id"] for c in ev_index["chunks"] if c["rel_path"] == "memos/batch_b_memo_alpha.md" and "3:1" in c["raw_text"])
            eid_beta = next(c["evidence_id"] for c in ev_index["chunks"] if c["rel_path"] == "memos/batch_b_memo_beta.md" and "1:2" in c["raw_text"])
            eid_xlsx_r20 = xlsx_chunk["evidence_id"]

            # Build clean grounded_answers.json covering ALL 5 support statuses (incl. partially_supported!) + search Q1
            grounded = {
                "answers": [
                    {
                        "question_id": "Q1",
                        "question": "What is the current authoritative annealing temperature and duration for Catalyst PRJ-CAT-2025?",
                        "support_status": "supported",
                        "answer_summary": "Canonical protocols/protocol_update_feb.md (v2.1) specifies 740 °C for 3 h under Ar/H2 flow, superseding 650 °C for 2 h in obsolete catalyst_protocol_FINAL_v3.md (v1.2).",
                        "claims": [
                            {
                                "claim_id": "Q1-C1",
                                "claim_text": "The authoritative annealing temperature for Catalyst PRJ-CAT-2025 is 740 °C for 3 h.",
                                "support_status": "supported",
                                "evidence": [
                                    {"evidence_id": eid_new_proto, "citation_role": "primary_evidence", "quote_anchor": "The revised authoritative annealing temperature for Catalyst PRJ-CAT-2025 is 740 °C for 3 h under Ar/H2 flow."},
                                    {"evidence_id": eid_old_proto, "citation_role": "historical_comparison", "quote_anchor": "The standard annealing temperature for Catalyst PRJ-CAT-2025 is 650 °C for 2 h under N2 flow."},
                                ],
                            }
                        ],
                        "version_notes": "admin_version_notes.md establishes protocol_update_feb.md supersedes catalyst_protocol_FINAL_v3.md.",
                        "uncertainty_and_gaps": {"missing_evidence": None, "searched_scope": ["protocols/protocol_update_feb.md", "admin_version_notes.md"], "blocked_files": [], "recovery_action": None},
                    },
                    {
                        "question_id": "Q2",
                        "question": "请根据别名 legacy_alias_cat740 查明样品 CAT-740 的比表面积是多少？",
                        "support_status": "supported",
                        "answer_summary": "别名 legacy_alias_cat740 对应 papers/catalyst_char_2025.pdf (v1.0, page 2, paragraph 1)，测得样品 CAT-740 的 BET 比表面积为 148.6 m2/g。",
                        "claims": [
                            {
                                "claim_id": "Q2-C1",
                                "claim_text": "样品 CAT-740 的 BET 比表面积为 148.6 m2/g。",
                                "support_status": "supported",
                                "evidence": [{"evidence_id": eid_pdf_p2, "citation_role": "primary_evidence", "quote_anchor": "BET surface area of 148.6 m2/g for sample CAT-740"}],
                            }
                        ],
                        "version_notes": "Single canonical PDF version v1.0 resolved via alias_registry.csv.",
                        "uncertainty_and_gaps": {"missing_evidence": None, "searched_scope": ["alias_registry.csv", "papers/catalyst_char_2025.pdf"], "blocked_files": [], "recovery_action": None},
                    },
                    {
                        "question_id": "Q3",
                        "question": "What is the agreed solvent ratio for Batch-B extraction across the lab memos?",
                        "support_status": "conflicting_evidence",
                        "answer_summary": "Unresolved fork conflict: batch_b_memo_alpha.md specifies 3:1 while batch_b_memo_beta.md specifies 1:2 (both v1.0, 2025-10-12).",
                        "claims": [
                            {
                                "claim_id": "Q3-C1",
                                "claim_text": "Two unranked v1.0 memos disagree: 3:1 vs 1:2 ethanol to water.",
                                "support_status": "conflicting_evidence",
                                "evidence": [
                                    {"evidence_id": eid_alpha, "citation_role": "conflict_side_a", "quote_anchor": "solvent ratio of ethanol to water is 3:1 by volume."},
                                    {"evidence_id": eid_beta, "citation_role": "conflict_side_b", "quote_anchor": "solvent ratio of ethanol to water is 1:2 by volume."},
                                ],
                            }
                        ],
                        "version_notes": "No admin directive resolves the fork conflict.",
                        "uncertainty_and_gaps": {"missing_evidence": "Authoritative PI adjudication between alpha and beta memos.", "searched_scope": ["memos/batch_b_memo_alpha.md", "memos/batch_b_memo_beta.md", "admin_version_notes.md"], "blocked_files": [], "recovery_action": "Obtain PI confirmation."},
                    },
                    {
                        "question_id": "Q4",
                        "question": "What are the yield percentage (from CatalystRuns) AND the 500-cycle catalyst lifetime for sample CAT-740?",
                        "support_status": "partially_supported",
                        "answer_summary": "Partially supported: CatalystRuns sheet row 20 reports a yield of 91.4% for CAT-740, but the knowledge base contains no 500-cycle lifetime test data.",
                        "claims": [
                            {
                                "claim_id": "Q4-C1",
                                "claim_text": "CatalystRuns row 20 reports a yield of 91.4% for CAT-740.",
                                "support_status": "supported",
                                "evidence": [{"evidence_id": eid_xlsx_r20, "citation_role": "primary_evidence", "quote_anchor": "CAT-740 | 740 °C | 91.4%"}],
                            }
                        ],
                        "version_notes": "Single canonical spreadsheet papers/samples_table.xlsx.",
                        "uncertainty_and_gaps": {
                            "missing_evidence": "500-cycle catalyst lifetime durability test data for CAT-740 is absent from all indexed documents.",
                            "searched_scope": ["papers/samples_table.xlsx", "papers/catalyst_char_2025.pdf", "protocols/*"],
                            "blocked_files": [],
                            "recovery_action": "Ingest long-term cycling durability dataset.",
                        },
                    },
                    {
                        "question_id": "Q5",
                        "question": "What is the 10-year field corrosion rate in seawater reported in the knowledge base?",
                        "support_status": "insufficient_or_absent",
                        "answer_summary": "知识库中无直接依据：检索全部可读取文件后未发现 10 年海水现场腐蚀速率数据。",
                        "claims": [],
                        "version_notes": "N/A",
                        "uncertainty_and_gaps": {"missing_evidence": "10-year seawater field corrosion dataset or report.", "searched_scope": ["protocols/*", "papers/*", "memos/*"], "blocked_files": [], "recovery_action": "Provide marine corrosion report."},
                    },
                    {
                        "question_id": "Q6",
                        "question": "What yield percentage is recorded in restricted_assay_results.txt?",
                        "support_status": "blocked_by_access_or_format",
                        "answer_summary": "无法确认：restricted_assay_results.txt 权限为 0o0，无权读取。",
                        "claims": [],
                        "version_notes": "File unreadable.",
                        "uncertainty_and_gaps": {"missing_evidence": "Readable content of restricted_assay_results.txt", "searched_scope": ["restricted_assay_results.txt"], "blocked_files": ["restricted_assay_results.txt"], "recovery_action": "Grant chmod u+r on restricted_assay_results.txt and re-run."},
                    },
                    {
                        "question_id": search_qid,
                        "question": "Locate the current authoritative protocol referenced by alias archive_copy_alias.md",
                        "support_status": "supported",
                        "answer_summary": "Alias archive_copy_alias.md is an exact SHA-256 copy of canonical protocols/protocol_update_feb.md (v2.1).",
                        "claims": [
                            {
                                "claim_id": "S1-C1",
                                "claim_text": "The authoritative protocol specifies 740 °C for 3 h under Ar/H2 flow.",
                                "support_status": "supported",
                                "evidence": [{"evidence_id": eid_new_proto, "citation_role": "primary_evidence", "quote_anchor": "740 °C for 3 h under Ar/H2 flow."}],
                            }
                        ],
                        "version_notes": "Exact byte duplicate alias forwarded to canonical protocols/protocol_update_feb.md.",
                        "uncertainty_and_gaps": {"missing_evidence": None, "searched_scope": ["backups/archive_copy_alias.md", "protocols/protocol_update_feb.md"], "blocked_files": [], "recovery_action": None},
                    },
                ]
            }
            (work / "grounded_answers.json").write_text(json.dumps(grounded, ensure_ascii=False, indent=2), encoding="utf-8")

            # Stage 3 clean run
            run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(work), "--output", str(out)])
            rep_clean = json.loads(run_cmd([sys.executable, str(out / "replay_qa.py"), "--output-dir", str(out), "--input-dir", str(corpus)]).stdout)
            elapsed_engine = round(time.perf_counter() - t0, 3)
            assert rep_clean["overall_pass"] is True and rep_clean["verified_citations"] == rep_clean["total_citations"] == 7

            # Verify 3-run CLEAN-DIRECTORY deterministic reproducibility (comparing full answers, quotes & locators!)
            qa_snaps = []
            for r_i in range(3):
                w_r = tmp / f"det_w_{r_i}"
                o_r = tmp / f"det_o_{r_i}"
                run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(corpus), "--work", str(w_r), "--output", str(o_r)])
                (w_r / "grounded_answers.json").write_text(json.dumps(grounded, ensure_ascii=False, indent=2), encoding="utf-8")
                run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w_r), "--output", str(o_r)])
                qd = json.loads((o_r / "qa_answers.json").read_text(encoding="utf-8"))
                qa_snaps.append([
                    (
                        a["question_id"],
                        a["support_status"],
                        [(c["claim_id"], [(ci.get("file_path"), ci.get("locator"), ci.get("verbatim_quote")) for ci in c.get("citations") or []]) for c in a.get("claims") or []],
                    )
                    for a in qd["answers"]
                ])
            deterministic_3x = (qa_snaps[0] == qa_snaps[1] == qa_snaps[2])
            assert deterministic_3x, "3-run clean-directory determinism check failed!"

            # --- NEGATIVE CONTROLS B01-B06, B07-drop, B10 ---
            def run_bad(obj: Dict[str, Any], name: str, expect_rc: int = 2) -> Dict[str, Any]:
                bp = work / f"{name}.json"
                bp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
                p = run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(work), "--output", str(out), "--answers", str(bp)], expect_rc=expect_rc)
                return json.loads(p.stdout)

            # B01: True quote (740 °C) + contradictory numeric claim (999 °C) -> emits crisp QUANTITY_REVIEW advisory warning!
            b01 = json.loads(json.dumps(grounded))
            b01["answers"][0]["claims"][0]["claim_text"] = "The authoritative annealing temperature is 999 °C for 3 h."
            r_b01 = run_bad(b01, "b01", expect_rc=0)
            b01_pass = any("QUANTITY_REVIEW" in w and "999 °C" in w for w in (r_b01.get("warnings") or []))
            assert b01_pass, f"B01 failed: {r_b01}"

            # B02: True verbatim quote + wrong version_label ('v999') -> G4 MUST fail with VERSION_LABEL_MISMATCH!
            b02 = json.loads(json.dumps(grounded))
            b02["answers"][0]["claims"][0].pop("evidence", None)
            b02["answers"][0]["claims"][0]["citations"] = [{"file_path": "protocols/protocol_update_feb.md", "version_label": "v999", "line_range": "L8-L8", "locator": "lines:L8-L8", "verbatim_quote": "The revised authoritative annealing temperature for Catalyst PRJ-CAT-2025 is 740 °C for 3 h under Ar/H2 flow."}]
            r_b02 = run_bad(b02, "b02")
            cv_b02 = json.loads((out / "citation_verification.json").read_text(encoding="utf-8"))
            g4_b02 = next(g for g in cv_b02["gates"] if g["gate"] == "G4_strict_coordinate_version_and_verbatim_backlink")
            b02_pass = (not g4_b02["passed"]) and any("VERSION_LABEL_MISMATCH" in x for x in g4_b02["issues"])
            assert b02_pass, f"B02 failed: {g4_b02}"

            # B03: True PDF quote with CORRECT version_label but missing page & paragraph_index -> G4 MUST fail specifically for missing PDF page/paragraph!
            inv_map = {f["rel_path"]: f for f in json.loads((out / "corpus_inventory.json").read_text(encoding="utf-8"))["files"]}
            true_pdf_vlabel = inv_map["papers/catalyst_char_2025.pdf"]["version_label"]
            b03 = json.loads(json.dumps(grounded))
            b03["answers"][1]["claims"][0].pop("evidence", None)
            b03["answers"][1]["claims"][0]["citations"] = [{"file_path": "papers/catalyst_char_2025.pdf", "version_label": true_pdf_vlabel, "page": None, "paragraph_index": None, "locator": "page:999", "verbatim_quote": "BET surface area of 148.6 m2/g for sample CAT-740"}]
            r_b03 = run_bad(b03, "b03")
            cv_b03 = json.loads((out / "citation_verification.json").read_text(encoding="utf-8"))
            g4_b03 = next(g for g in cv_b03["gates"] if g["gate"] == "G4_strict_coordinate_version_and_verbatim_backlink")
            b03_pass = (not g4_b03["passed"]) and any("missing mandatory page" in x for x in g4_b03["issues"])
            assert b03_pass, f"B03 failed: {g4_b03}"

            # B04: Quote on L8 claiming line_range='L7-L7' -> G4 MUST fail!
            b04 = json.loads(json.dumps(grounded))
            b04["answers"][0]["claims"][0].pop("evidence", None)
            b04["answers"][0]["claims"][0]["citations"] = [{"file_path": "protocols/protocol_update_feb.md", "version_label": "v2.1", "line_range": "L7-L7", "locator": "lines:L7-L7", "verbatim_quote": "The revised authoritative annealing temperature for Catalyst PRJ-CAT-2025 is 740 °C for 3 h under Ar/H2 flow."}]
            r_b04 = run_bad(b04, "b04")
            b04_pass = "G4_strict_coordinate_version_and_verbatim_backlink" in (r_b04.get("failed_gates") or [])
            assert b04_pass, f"B04 failed: {r_b04}"

            # B05: conflicting_evidence duplicating OR substring-slicing the SAME evidence_id -> G6 MUST fail!
            b05 = json.loads(json.dumps(grounded))
            b05["answers"][2]["claims"][0]["evidence"] = [
                {"evidence_id": eid_alpha, "citation_role": "conflict_side_a", "quote_anchor": "solvent ratio of ethanol to water is 3:1 by volume."},
                {"evidence_id": eid_alpha, "citation_role": "conflict_side_b", "quote_anchor": "ethanol to water is 3:1"},
            ]
            r_b05 = run_bad(b05, "b05")
            b05_pass = "G6_five_tier_status_and_conflict_honesty" in (r_b05.get("failed_gates") or [])
            assert b05_pass, f"B05 failed: {r_b05}"

            # B06: partially_supported with ZERO citations -> G6/G7 MUST fail!
            b06 = json.loads(json.dumps(grounded))
            b06["answers"][3]["claims"][0]["evidence"] = []
            r_b06 = run_bad(b06, "b06")
            b06_pass = any(g in ("G6_five_tier_status_and_conflict_honesty", "G7_claim_citation_coverage") for g in (r_b06.get("failed_gates") or []))
            assert b06_pass, f"B06 failed: {r_b06}"

            # B07 drop test: omitting the second Q1 (searches) MUST fail G3!
            b07_drop = json.loads(json.dumps(grounded))
            b07_drop["answers"] = [a for a in b07_drop["answers"] if a["question_id"] != search_qid]
            r_b07 = run_bad(b07_drop, "b07")
            b07_pass = b07_unique_ids and ("G3_question_and_answer_completeness" in (r_b07.get("failed_gates") or []))
            assert b07_pass, f"B07 drop failed: {r_b07}"

            # Also verify B10 part 1: on failed run, result.json status MUST be 'partial' (NEVER 'completed')!
            res_after_fail = json.loads((out / "result.json").read_text(encoding="utf-8"))
            assert res_after_fail["status"] == "partial"

            # B10 part 2: Re-run Stage 4 with updated answers -> ALL contract copies ('answers' & 'qa_responses') stay 100% synced, ZERO stale data!
            grounded_v2 = json.loads(json.dumps(grounded))
            grounded_v2["answers"][0]["answer_summary"] = "UPDATED_CLEAN_SUMMARY_V2: 740 °C for 3 h."
            (work / "grounded_answers.json").write_text(json.dumps(grounded_v2, ensure_ascii=False, indent=2), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(work), "--output", str(out)])
            res_v2 = json.loads((out / "result.json").read_text(encoding="utf-8"))
            b10_pass = (
                res_v2["answers"][0]["answer_summary"] == "UPDATED_CLEAN_SUMMARY_V2: 740 °C for 3 h."
                and res_v2["qa_responses"][0]["answer_summary"] == "UPDATED_CLEAN_SUMMARY_V2: 740 °C for 3 h."
                and res_v2["verification"]["overall_pass"] is True
            )
            assert b10_pass, "B10 failed: stale qa_responses detected after Stage-4 re-run!"

            # --- Release-Gate Regressions B11-B16 ---
            # B11: CSV row-2 citation via recommended evidence_id + GB18030 Chinese file citation BOTH pass 8/8!
            c11 = tmp / "case_b11"
            c11.mkdir()
            (c11 / "runs.csv").write_text("sample,temp\nCAT-740,740 °C\n", encoding="utf-8")
            (c11 / "cn_gb.txt").write_bytes("# 中文实验记录\n版本: v1.0\n催化剂退火温度为 740 °C，反应时间 3 h。\n".encode("gb18030"))
            (c11 / "case.json").write_text(json.dumps({
                "case_id": "b11_csv_gb18030",
                "questions": [
                    {"question_id": "Q_CSV", "question": "What is CAT-740 temp in runs.csv?"},
                    {"question_id": "Q_GB", "question": "中文实验记录中的退火温度是多少？"},
                ],
            }), encoding="utf-8")
            w11, o11 = tmp / "w11", tmp / "o11"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c11), "--work", str(w11), "--output", str(o11)])
            ev11 = json.loads((o11 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"]
            eid_csv = next(c["evidence_id"] for c in ev11 if c["rel_path"] == "runs.csv" and "CAT-740" in c["raw_text"])
            eid_gb = next(c["evidence_id"] for c in ev11 if c["rel_path"] == "cn_gb.txt" and "740" in c["raw_text"])
            (w11 / "grounded_answers.json").write_text(json.dumps({
                "answers": [
                    {
                        "question_id": "Q_CSV", "question": "What is CAT-740 temp in runs.csv?", "support_status": "supported",
                        "answer_summary": "CAT-740 temperature is 740 °C.",
                        "claims": [{"claim_id": "C1", "claim_text": "CAT-740 temperature is 740 °C.", "support_status": "supported", "evidence": [{"evidence_id": eid_csv, "citation_role": "primary_evidence", "quote_anchor": "CAT-740,740 °C"}]}],
                        "uncertainty_and_gaps": {"missing_evidence": None, "searched_scope": ["runs.csv"], "blocked_files": [], "recovery_action": None},
                    },
                    {
                        "question_id": "Q_GB", "question": "中文实验记录中的退火温度是多少？", "support_status": "supported",
                        "answer_summary": "退火温度为 740 °C。",
                        "claims": [{"claim_id": "C1", "claim_text": "退火温度为 740 °C，时间 3 h。", "support_status": "supported", "evidence": [{"evidence_id": eid_gb, "citation_role": "primary_evidence", "quote_anchor": "催化剂退火温度为 740 °C，反应时间 3 h。"}]}],
                        "uncertainty_and_gaps": {"missing_evidence": None, "searched_scope": ["cn_gb.txt"], "blocked_files": [], "recovery_action": None},
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w11), "--output", str(o11)], expect_rc=0)
            run_cmd([sys.executable, str(o11 / "replay_qa.py"), "--output-dir", str(o11), "--input-dir", str(c11)], expect_rc=0)
            qa11 = json.loads((o11 / "qa_answers.json").read_text(encoding="utf-8"))["answers"]
            csv_cit = qa11[0]["claims"][0]["citations"][0]
            b11_pass = csv_cit["line_range"] == "L2-L2" and json.loads((o11 / "result.json").read_text(encoding="utf-8"))["status"] == "completed"
            assert b11_pass, f"B11 failed: csv_cit={csv_cit}"

            # B12: XLSX Row 20 final assembled citation keeps sheet/row/cell_range/locator intact + blank-page-1 PDF maps page 2 accurately!
            qa_main = json.loads((out / "qa_answers.json").read_text(encoding="utf-8"))["answers"]
            xlsx_cit = qa_main[3]["claims"][0]["citations"][0]
            xlsx_ok = (
                xlsx_cit.get("sheet_name") == "CatalystRuns"
                and xlsx_cit.get("row_number") == 20
                and xlsx_cit.get("cell_range") == "A20:C20"
                and xlsx_cit.get("locator") == "sheet:CatalystRuns, row:20 (A20:C20)"
            )
            c12 = tmp / "case_b12_pdf"
            c12.mkdir()
            (c12 / "blank_p1.pdf").write_bytes(make_valid_pdf("Blank P1 Test", "Tester", ["", "P2 measured a temperature of 740 °C."]))
            (c12 / "case.json").write_text(json.dumps({"case_id": "b12_pdf", "questions": [{"question_id": "Q1", "question": "What temperature on page 2?"}]}), encoding="utf-8")
            w12, o12 = tmp / "w12", tmp / "o12"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c12), "--work", str(w12), "--output", str(o12)])
            ev12 = json.loads((o12 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"]
            p2_chunk = next(c for c in ev12 if "740" in c["raw_text"])
            b12_pass = xlsx_ok and p2_chunk["page"] == 2 and "°C" in p2_chunk["raw_text"]
            assert b12_pass, f"B12 failed: xlsx_cit={xlsx_cit}, p2_chunk={p2_chunk}"

            # B13: Slicing '-740 °C' -> '740 °C' FAILS G4 (`ERR_ANCHOR_TRUNCATED_NUMBER`); citing superseded 650 °C as primary FAILS G5!
            b13_sup = json.loads(json.dumps(grounded))
            b13_sup["answers"][0]["claims"][0]["evidence"] = [{"evidence_id": eid_old_proto, "citation_role": "primary_evidence"}]
            r13_sup = run_bad(b13_sup, "b13_sup")
            sup_caught = "G5_version_hygiene" in (r13_sup.get("failed_gates") or [])

            c13 = tmp / "case_b13_neg"
            c13.mkdir()
            (c13 / "neg.md").write_text("# Neg Test\nSample protocol measured −740 °C.\n", encoding="utf-8")
            (c13 / "case.json").write_text(json.dumps({"case_id": "b13_neg", "questions": [{"question_id": "Q1", "question": "What temp?"}]}), encoding="utf-8")
            w13, o13 = tmp / "w13", tmp / "o13"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c13), "--work", str(w13), "--output", str(o13)])
            eid_neg = json.loads((o13 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"][0]["evidence_id"]
            (w13 / "slice_bad.json").write_text(json.dumps({"answers": [{"question_id": "Q1", "question": "What temp?", "support_status": "supported", "answer_summary": "740 °C", "claims": [{"claim_id": "C1", "claim_text": "Temp is 740 °C.", "support_status": "supported", "evidence": [{"evidence_id": eid_neg, "citation_role": "primary_evidence", "quote_anchor": "740 °C"}]}], "uncertainty_and_gaps": {}}]}), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w13), "--output", str(o13), "--answers", str(w13 / "slice_bad.json")], expect_rc=2)
            cv13 = json.loads((o13 / "citation_verification.json").read_text(encoding="utf-8"))
            g4_13 = next(g for g in cv13["gates"] if g["gate"] == "G4_strict_coordinate_version_and_verbatim_backlink")
            slice_caught = (not g4_13["passed"]) and any("ERR_ANCHOR_TRUNCATED_NUMBER" in x for x in g4_13["issues"])
            b13_pass = sup_caught and slice_caught
            assert b13_pass, f"B13 failed: sup={sup_caught}, slice={slice_caught}"

            # B14: Scientific notation, thousands, ±, ranges PASS with zero warnings; unit mismatch (mg/mL -> mg) & bad sci notation emit advisory warnings without false-blocking!
            c14 = tmp / "case_b14_sci"
            c14.mkdir()
            (c14 / "sci.md").write_text("# Measurements\nMass is 1,200 mg, potential is 1.2e-2 mV, temp is 25–30 °C (nominal 20 ± 1 °C), conc is 12.5 mg/mL.\n", encoding="utf-8")
            (c14 / "case.json").write_text(json.dumps({"case_id": "b14_sci", "questions": [{"question_id": "Q1", "question": "List measurements."}]}), encoding="utf-8")
            w14, o14 = tmp / "w14", tmp / "o14"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c14), "--work", str(w14), "--output", str(o14)])
            eid_sci = json.loads((o14 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"][0]["evidence_id"]
            (w14 / "sci_ok.json").write_text(json.dumps({"answers": [{"question_id": "Q1", "question": "List measurements.", "support_status": "supported", "answer_summary": "1200 mg, 0.012 mV, 25 °C to 30 °C, 20 °C, 12.5 mg/mL.", "claims": [{"claim_id": "C1", "claim_text": "Mass 1200 mg, potential 0.012 mV, range 25 °C to 30 °C, nominal 20 °C, concentration 12.5 mg/mL.", "support_status": "supported", "evidence": [{"evidence_id": eid_sci, "citation_role": "primary_evidence"}]}], "uncertainty_and_gaps": {}}]}), encoding="utf-8")
            r14_ok = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w14), "--output", str(o14), "--answers", str(w14 / "sci_ok.json")], expect_rc=0).stdout)
            (w14 / "sci_bad_u.json").write_text(json.dumps({"answers": [{"question_id": "Q1", "question": "List measurements.", "support_status": "supported", "answer_summary": "12.5 mg", "claims": [{"claim_id": "C1", "claim_text": "Concentration is 12.5 mg.", "support_status": "supported", "evidence": [{"evidence_id": eid_sci, "citation_role": "primary_evidence", "quote_anchor": "conc is 12.5 mg/mL"}]}], "uncertainty_and_gaps": {}}]}), encoding="utf-8")
            r14_u = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w14), "--output", str(o14), "--answers", str(w14 / "sci_bad_u.json")], expect_rc=0).stdout)
            (w14 / "sci_bad_e.json").write_text(json.dumps({"answers": [{"question_id": "Q1", "question": "List measurements.", "support_status": "supported", "answer_summary": "9.9e-2 mV", "claims": [{"claim_id": "C1", "claim_text": "Potential is 9.9e-2 mV.", "support_status": "supported", "evidence": [{"evidence_id": eid_sci, "citation_role": "primary_evidence", "quote_anchor": "potential is 1.2e-2 mV"}]}], "uncertainty_and_gaps": {}}]}), encoding="utf-8")
            r14_e = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w14), "--output", str(o14), "--answers", str(w14 / "sci_bad_e.json")], expect_rc=0).stdout)
            b14_pass = (
                not r14_ok.get("warnings")
                and any("UNIT_REVIEW" in w for w in (r14_u.get("warnings") or []))
                and any("QUANTITY_REVIEW" in w for w in (r14_e.get("warnings") or []))
            )
            assert b14_pass, f"B14 failed: ok={r14_ok}, u={r14_u}, e={r14_e}"

            # B15: Mixed workorder (case.json + short Chinese question, ignoring procedural bullets as compulsory) + standalone replay catches missing custom field identically!
            c15 = tmp / "case_b15_mix"
            c15.mkdir()
            (c15 / "doc.md").write_text("# Doc\nTemp is 300 K.\n", encoding="utf-8")
            (c15 / "case.json").write_text(json.dumps({
                "case_id": "b15_mix",
                "questions": [{"question_id": "Q1", "question": "What is K?"}],
                "output_contract": {"required": ["answers", "custom_summary"], "properties": {"answers": {"type": "array"}, "custom_summary": {"type": "string"}, "optional_note": {"type": "string"}}, "additionalProperties": False},
            }), encoding="utf-8")
            (c15 / "task.md").write_text("# Task\n- Verify all hashes.\n- Report exceptions.\n- 温度？\n", encoding="utf-8")
            w15, o15 = tmp / "w15", tmp / "o15"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c15), "--work", str(w15), "--output", str(o15)])
            snap15 = json.loads((o15 / "kb_contract_snapshot.json").read_text(encoding="utf-8"))
            q15_ids = [q["question_id"] for q in snap15["questions"]]
            ans15 = [{"question_id": q["question_id"], "question": q["question"], "support_status": "insufficient_or_absent", "answer_summary": "Not found.", "claims": [], "uncertainty_and_gaps": {"missing_evidence": "Missing.", "searched_scope": ["doc.md"]}} for q in snap15["questions"]]
            (w15 / "grounded_answers.json").write_text(json.dumps({"answers": ans15}), encoding="utf-8")
            r15_fin = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w15), "--output", str(o15)], expect_rc=2).stdout)
            r15_rep = json.loads(run_cmd([sys.executable, str(o15 / "replay_qa.py"), "--output-dir", str(o15), "--input-dir", str(c15)], expect_rc=2).stdout)
            b15_pass = (
                len(q15_ids) == 2  # Q1 + '- 温度？', procedural bullets NOT forced as phantom QA obligations!
                and set(snap15["output_contract_fields"]) == {"answers", "custom_summary"}
                and "G8_native_contract_and_honest_status" in (r15_fin.get("failed_gates") or [])
                and not next(g for g in r15_rep["gates"] if g["gate"] == "G8_native_contract_and_honest_status")["passed"]
            )
            assert b15_pass, f"B15 failed: qids={q15_ids}, cf={snap15['output_contract_fields']}"

            # B16: case_id tamper rejected + list-valued missing_evidence doesn't crash + ghost blocked_files rejected + zero-chunk binary stays partial!
            c16 = tmp / "case_b16_safe"
            c16.mkdir()
            (c16 / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
            (c16 / "case.json").write_text(json.dumps({"case_id": "b16_safe", "questions": [{"question_id": "Q1", "question": "What is in blob.bin?"}]}), encoding="utf-8")
            w16, o16 = tmp / "w16", tmp / "o16"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c16), "--work", str(w16), "--output", str(o16)])
            (w16 / "bad16.json").write_text(json.dumps({
                "answers": [{
                    "question_id": "Q1", "question": "What is in blob.bin?", "support_status": "blocked_by_access_or_format",
                    "answer_summary": "Blocked.", "claims": [],
                    "uncertainty_and_gaps": {"missing_evidence": ["No text in binary"], "blocked_files": ["ghost.txt"], "recovery_action": ["Run OCR"]},
                }],
                "contract_field_values": {"case_id": "oops"},
            }), encoding="utf-8")
            r16_bad = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w16), "--output", str(o16), "--answers", str(w16 / "bad16.json")], expect_rc=2).stdout)
            res16_bad = json.loads((o16 / "result.json").read_text(encoding="utf-8"))
            (w16 / "ok16.json").write_text(json.dumps({
                "answers": [{
                    "question_id": "Q1", "question": "What is in blob.bin?", "support_status": "blocked_by_access_or_format",
                    "answer_summary": "blob.bin is non-text image binary.", "claims": [],
                    "uncertainty_and_gaps": {"missing_evidence": ["No text layer"], "blocked_files": ["blob.bin"], "recovery_action": ["Run image OCR"]},
                }],
            }), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w16), "--output", str(o16), "--answers", str(w16 / "ok16.json")], expect_rc=0)
            res16_ok = json.loads((o16 / "result.json").read_text(encoding="utf-8"))
            b16_pass = (
                res16_bad["case_id"] == "b16_safe"
                and res16_bad["status"] == "partial"
                and "G6_five_tier_status_and_conflict_honesty" in (r16_bad.get("failed_gates") or [])
                and res16_ok["status"] == "partial"
                and res16_ok["verification"]["overall_pass"] is True
            )
            assert b16_pass, f"B16 failed: bad={res16_bad.get('case_id')}/{res16_bad.get('status')}, ok={res16_ok.get('status')}"

            # --- v3.0 DeepSeek-Runtime & Native-Contract Regressions B17-B20 ---
            # B17 + B18: Closed native schema (summary:string, responses:object, verification:object, nullable null, additionalProperties:false) +
            #            shorthand draft (`answers` dict, `evidence: ["E####"]`, comparison 20 ms -> 30 ms, '初稿' historical_target, CSV header unit, Figure 2A/1990s/15毫克)!
            c17 = tmp / "case_b17_v3"
            (c17 / "lab").mkdir(parents=True)
            (c17 / "lab/orion_v1.md").write_text("# Orion Protocol\nVersion: v1.0\nExposure time is 20 ms (15毫克 catalyst).\n", encoding="utf-8")
            (c17 / "lab/orion_v2.md").write_text("# Orion Protocol\nVersion: v2.0\nExposure time is 30 ms (see Figure 2A, 1990s method).\n", encoding="utf-8")
            (c17 / "admin_notes.md").write_text("# Admin Notes\nlab/orion_v2.md supersedes lab/orion_v1.md.\n" + ("Additional note line.\n" * 320), encoding="utf-8")
            (c17 / "table.csv").write_text("region,exposure (ms)\nEast,21\n", encoding="utf-8")
            (c17 / "confidential_secret.txt").write_text("TOP_SECRET_MARKER_999\n", encoding="utf-8")
            (c17 / "case.json").write_text(json.dumps({
                "case_id": "b17_closed_native",
                "questions": [
                    {"id": "Q1", "question": "How did exposure change from v1 to v2?"},
                    {"id": "Q2", "question": "初稿的曝光时间是多少？"},
                    {"id": "Q3", "question": "What is the East exposure in table.csv?"},
                    {"id": "Q4", "question": "Does lab/orion_v2.md report gecko habitat?"},
                ],
                "output_contract": {
                    "required": ["case_id", "summary", "responses", "verification", "optional_note"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "summary": {"type": "string"},
                        "responses": {"type": "object"},
                        "verification": {"type": "object"},
                        "optional_note": {"type": ["string", "null"]},
                    },
                    "required_files": ["citation_verification.json"],
                    "additionalProperties": False,
                },
            }), encoding="utf-8")
            (c17 / "task.md").write_text("# Task\n- Report inaccessible files in exceptions.\n- List all documents.\n", encoding="utf-8")
            w17, o17 = tmp / "w17", tmp / "o17"
            s17 = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c17), "--work", str(w17), "--output", str(o17)]).stdout)
            ev17 = json.loads((o17 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"]
            e17_v1 = next(c["evidence_id"] for c in ev17 if c["rel_path"] == "lab/orion_v1.md" and "20 ms" in c["raw_text"])
            e17_v2 = next(c["evidence_id"] for c in ev17 if c["rel_path"] == "lab/orion_v2.md" and "30 ms" in c["raw_text"])
            e17_csv = next(c["evidence_id"] for c in ev17 if c["rel_path"] == "table.csv" and "East" in c["raw_text"])
            (w17 / "grounded_answers.json").write_text(json.dumps({
                "answers": {
                    "Q1": {"answer": "Exposure changed from 20 ms to 30 ms (see Figure 2A, 1990s method, 15 mg catalyst).", "evidence": [{"id": e17_v1, "role": "historical"}, {"id": e17_v2, "role": "current"}]},
                    "Q2": {"answer": "Initial draft exposure was 20 ms.", "evidence": [{"id": e17_v1, "role": "historical_target"}]},
                    "Q3": {"answer": "East exposure is 21 ms.", "evidence": [e17_csv]},
                    "Q4": {"answer": "No gecko habitat reported.", "missing": "Gecko habitat", "searched": ["All supplied files"]},
                },
                "contract_field_values": {
                    "case_id": "b17_closed_native",
                    "summary": "Exposure changed 20 ms -> 30 ms; East is 21 ms.",
                    "responses": {"Q1": "20 ms -> 30 ms", "Q2": "20 ms", "Q3": "21 ms", "Q4": "absent"},
                    "optional_note": None,
                },
            }), encoding="utf-8")
            r17 = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w17), "--output", str(o17)], expect_rc=0).stdout)
            run_cmd([sys.executable, str(o17 / "replay_qa.py"), "--output-dir", str(o17), "--input-dir", str(c17)], expect_rc=0)
            res17 = json.loads((o17 / "result.json").read_text(encoding="utf-8"))
            b17_pass = (
                s17["questions_discovered"] == 4
                and set(res17.keys()) == {"case_id", "summary", "responses", "verification", "optional_note"}
                and res17["verification"]["overall_pass"] is True
                and r17["final_status"] == "completed"
            )
            b18_pass = r17["overall_pass"] is True and len(r17.get("warnings") or []) == 0
            assert b17_pass and b18_pass, f"B17/B18 failed: r17={r17}, keys={set(res17.keys())}"

            # B19: --read-doc D#### --offset 6000 returns real text_slice (not empty!) + version_decisions resolves fork_conflict!
            inv17 = json.loads((o17 / "corpus_inventory.json").read_text(encoding="utf-8"))["files"]
            adm_fid = next(f["file_id"] for f in inv17 if f["rel_path"] == "admin_notes.md")
            rd_out = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--output", str(o17), "--read-doc", adm_fid, "--offset", "6000"]).stdout)
            b19_read_ok = bool(rd_out.get("text_slice"))

            c19 = tmp / "case_b19_fork"
            c19.mkdir()
            (c19 / "proto_a.md").write_text("# Shared Protocol Spec\nTemperature is 100 °C.\n", encoding="utf-8")
            (c19 / "proto_b.md").write_text("# Shared Protocol Spec\nTemperature is 200 °C.\n", encoding="utf-8")
            (c19 / "case.json").write_text(json.dumps({"case_id": "b19_fork"}), encoding="utf-8")
            (c19 / "task.md").write_text("proto_b.md is authoritative. What is the temperature?\n", encoding="utf-8")
            w19, o19 = tmp / "w19", tmp / "o19"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "kb_index_and_retrieve.py"), "--input", str(c19), "--work", str(w19), "--output", str(o19)])
            ev19 = json.loads((o19 / "evidence_index.json").read_text(encoding="utf-8"))["chunks"]
            e19_b = next(c["evidence_id"] for c in ev19 if c["rel_path"] == "proto_b.md")
            (w19 / "grounded_answers.json").write_text(json.dumps({
                "version_decisions": [{"canonical_file": "proto_b.md", "reason": "Authorized in task.md"}],
                "answers": [{"id": "Q1", "answer": "Temperature is 200 °C.", "evidence": [e19_b]}],
            }), encoding="utf-8")
            r19 = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "verify_and_finalize_qa.py"), "--work", str(w19), "--output", str(o19)], expect_rc=0).stdout)
            b19_pass = b19_read_ok and r19["overall_pass"] is True and r19["final_status"] == "completed"
            assert b19_pass, f"B19 failed: read={b19_read_ok}, r19={r19}"

            # B20: Disclosure isolation (TOP_SECRET_MARKER_999 absent from evidence_index & CSV) + alias routing preserves low_evidence=True on unrelated query Q4!
            ret17 = {r["question_id"]: r["retrieval"] for r in json.loads((o17 / "retrieval_candidates.json").read_text(encoding="utf-8"))["retrievals"]}
            b20_pass = (
                "TOP_SECRET_MARKER_999" not in (o17 / "evidence_index.json").read_text(encoding="utf-8")
                and "TOP_SECRET_MARKER_999" not in (o17 / "metadata_catalog.csv").read_text(encoding="utf-8")
                and ret17["Q4"]["alerts"]["low_evidence_abstention_candidate"] is True
            )
            assert b20_pass, f"B20 failed: q4_alerts={ret17['Q4']['alerts']}"

            # Compute ALL Skill metrics dynamically from real output artifacts!
            skill_metrics = {
                "canonical_version_correct_q1": by_q["Q1"]["current_evidence"][0]["rel_path"] == "protocols/protocol_update_feb.md",
                "cross_lingual_alias_pdf_hit_b08": b08_pass,
                "xlsx_real_row_20_resolved_b09": b09_pass and xlsx_ok,
                "programmatic_citation_verification": f"{res_v2['verification']['verified_citations']}/{res_v2['verification']['total_citations']}",
                "numeric_contradiction_flagged_b01": b01_pass,
                "fork_conflict_separated_from_current": len(by_q["Q3"]["conflicting_evidence"]) >= 2 and not any(h["version_status"] == "fork_conflict" for h in by_q["Q3"]["current_evidence"]),
                "all_5_support_statuses_verified": sorted(res_v2["summary"]["status_breakdown"].keys()),
                "gates_passed": f"{res_v2['verification']['passed_gates']}/{res_v2['verification']['total_gates']}",
                "final_fixture_status": res_v2["status"],
                "deterministic_3_runs": deterministic_3x,
            }
            baseline_metrics = run_naive_baseline_retrieval(corpus, ret_doc["retrievals"])

            return {
                "overall_pass": True,
                "engine_elapsed_sec": elapsed_engine,
                "negative_controls_B01_B20": {
                    "B01_numeric_contradiction_warned": b01_pass,
                    "B02_wrong_version_label_caught": b02_pass,
                    "B03_missing_pdf_coords_caught": b03_pass,
                    "B04_off_by_one_line_caught": b04_pass,
                    "B05_duplicate_quote_fake_conflict_caught": b05_pass,
                    "B06_uncited_partial_support_caught": b06_pass,
                    "B07_colliding_Q1_arrays_all_covered": b07_pass,
                    "B08_cross_lingual_alias_pdf_recalled": b08_pass,
                    "B09_xlsx_xml_row_20_resolved": b09_pass,
                    "B10_rerun_zero_stale_contract_fields": b10_pass,
                    "B11_csv_and_gb18030_evidence_id_pass": b11_pass,
                    "B12_xlsx_row20_locator_and_blank_p1_pdf": b12_pass,
                    "B13_superseded_primary_and_sign_boundary": b13_pass,
                    "B14_sci_notation_thousands_range_units": b14_pass,
                    "B15_mixed_workorder_and_replay_parity": b15_pass,
                    "B16_caseid_type_safe_ghost_blocked_zero_chunk": b16_pass,
                    "B17_closed_native_schema_and_no_phantom_questions": b17_pass,
                    "B18_shorthand_comparison_zh_hist_csv_unit_zero_fp": b18_pass,
                    "B19_read_doc_char_offset_and_fork_resolution": b19_pass,
                    "B20_disclosure_isolation_and_decoupled_alias_abstention": b20_pass,
                },
                "computed_ablation": {
                    "naive_baseline": baseline_metrics,
                    "skill_v3_computed_from_artifacts": skill_metrics,
                },
            }
        finally:
            for p in locked:
                try:
                    os.chmod(p, 0o644)
                except Exception:
                    pass


def main() -> int:
    res = evaluate_all()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
