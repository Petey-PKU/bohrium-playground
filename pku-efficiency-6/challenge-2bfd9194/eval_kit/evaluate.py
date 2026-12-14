#!/usr/bin/env python3
"""Self-contained evaluator for research-library-steward v2.0 (A01-A10 + computed ablation).

Computes EVERY metric dynamically from real generated output artifacts (zero hardcoded
Skill numbers!) and verifies 3-run deterministic reproducibility.
"""

from __future__ import annotations

import json
import os
import pathlib
import stat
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

from build_fixture import build_synthetic_library  # noqa: E402


def run_cmd(cmd: List[str], expect_rc: int | None = 0) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if expect_rc is not None and proc.returncode != expect_rc:
        raise AssertionError(f"Command failed (rc={proc.returncode}, exp={expect_rc}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc


def run_naive_baseline(corpus_dir: pathlib.Path) -> Dict[str, Any]:
    """Execute a genuine naive filename/mtime baseline on the same corpus to compute real metrics."""
    seen_basenames: Dict[str, str] = {}
    overwrites = 0
    silent_skips = 0
    corrupt_quarantined = 0
    for root, _, files in os.walk(corpus_dir):
        for fn in files:
            if fn in ("case.json", "task.md"):
                continue
            p = pathlib.Path(root) / fn
            try:
                mode = stat.S_IMODE(p.stat().st_mode)
                if (mode & 0o444) == 0:
                    silent_skips += 1
                    continue
                _ = p.read_bytes()
            except Exception:
                silent_skips += 1
                continue
            if fn in seen_basenames:
                overwrites += 1
            seen_basenames[fn] = str(p)

    p_old = corpus_dir / "protocols" / "catalyst_protocol_FINAL_v3.md"
    p_new = corpus_dir / "protocols" / "protocol_update_feb.md"
    canonical_correct = p_new.stat().st_mtime > p_old.stat().st_mtime
    return {
        "basename_overwrites": overwrites,
        "silent_skips": silent_skips,
        "canonical_correct_under_trap": canonical_correct,
        "corrupt_quarantined": corrupt_quarantined,
        "alias_search_hits": "not_implemented_in_naive_baseline",
        "zip_slip_blocked": "not_implemented_in_naive_baseline",
        "partial_order_preserved": "not_implemented_in_naive_baseline",
        "sign_difference_preserved": "not_implemented_in_naive_baseline",
    }


def evaluate_all() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="steward_v2_eval_") as td:
        tmp = pathlib.Path(td)
        outside = tmp / "outside_secret.txt"
        fx = build_synthetic_library(tmp / "input_corpus", outside)
        corpus = fx["base"]
        locked = fx["locked"]
        try:
            work = tmp / "work"
            out = tmp / "out"
            t0 = time.perf_counter()

            # Stage 1 (read-only audit + checkpoints)
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(corpus), "--work", str(work), "--output", str(out)])

            # A01: Stage 2 WITHOUT supplying required 'answers' contract field -> Gate G7 MUST FAIL (zero placeholder pass!)
            a01_proc = run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(work), "--output", str(out)], expect_rc=2)
            a01_rep = json.loads(a01_proc.stdout)
            a01_pass = "G7_native_contract_and_zero_placeholder" in (a01_rep.get("failed_gates") or [])
            assert a01_pass, f"A01 failed: expected G7 failure on missing 'answers', got {a01_rep}"

            # Check initial manifest/lineage invariants before overrides
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            lineage = json.loads((out / "version_lineage.json").read_text(encoding="utf-8"))
            exc_doc = json.loads((out / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
            search_doc = json.loads((out / "search_results.json").read_text(encoding="utf-8"))
            by_rel = {f["source_rel_path"]: f for f in manifest["files"]}

            # A02: Orphaned obsolete singleton MUST have canonical_file_id=None
            retired_doc = next(d for d in lineage["documents"] if any(m["rel_path"] == "protocols/retired_legacy_spec.md" for m in d["members"]))
            a02_pass = (retired_doc["canonical_file_id"] is None) and (by_rel["protocols/retired_legacy_spec.md"]["version_status"] == "obsolete_no_replacement")
            assert a02_pass, f"A02 failed: {retired_doc}"

            # A03: Partial-order branches (A->C and B->C) MUST NOT forge A->B and MUST set fork_conflict + canonical=None!
            branch_doc = next(d for d in lineage["documents"] if any(m["rel_path"] == "branches/branch_base.md" for m in d["members"]))
            forged_ab = any(
                e["relation"] in ("administratively_supersedes", "content_revision_of")
                and {e["from_id"], e["to_id"]} == {by_rel["branches/branch_alpha.md"]["file_id"], by_rel["branches/branch_beta.md"]["file_id"]}
                for e in branch_doc["edges"]
            )
            a03_pass = (not forged_ab) and branch_doc["fork_conflict"] and (branch_doc["canonical_file_id"] is None)
            assert a03_pass, f"A03 failed: {branch_doc}"

            # A05: Ambiguous basename 'notes.txt' in admin notes MUST emit ERR_AMBIGUOUS_BASENAME_REF!
            err_codes = {e["error_code"] for e in exc_doc["exceptions"]}
            a05_pass = "ERR_AMBIGUOUS_BASENAME_REF" in err_codes
            assert a05_pass, f"A05 failed: err_codes={err_codes}"

            # A06: Scientific sign difference (+0.12 mV vs -0.12 mV) MUST NOT merge as alternate_representation_alias!
            a06_pass = (
                by_rel["calibrations/sensor_pos.txt"]["version_status"] != "alternate_representation_alias"
                and by_rel["calibrations/sensor_neg.txt"]["version_status"] != "alternate_representation_alias"
            )
            assert a06_pass, "A06 failed: scientific sign difference collapsed as equivalent!"

            # A08: Truncated PDF containing 'endobj' but missing '%%EOF' MUST be quarantined with ERR_CORRUPT_FILE!
            trunc_rec = by_rel["corrupt/truncated_with_endobj.pdf"]
            a08_pass = trunc_rec["disposition"] == "quarantined" and trunc_rec["sniff"]["is_corrupt"] is True
            assert a08_pass, f"A08 failed: {trunc_rec}"

            # Verify PDF /Creator ('Microsoft Word 2025') was NOT misclassified as author!
            pdf_rec = by_rel["papers/实验报告_催化剂表征 (2025) #1.pdf"]
            assert pdf_rec["metadata"]["authors"]["value"] is None, f"PDF /Creator leaked into authors: {pdf_rec['metadata']['authors']}"
            # Verify 0600 file permission was NOT widened to 0644!
            priv_target = out / by_rel["protocols/owner_only_protocol.txt"]["target_rel_path"]
            assert (stat.S_IMODE(priv_target.stat().st_mode) & 0o077) == 0, "Restricted 0600 permission was widened!"
            # Verify out-of-scope symlink was NOT followed!
            assert "ERR_SYMLINK_OUTSIDE_SCOPE" in err_codes
            assert by_rel["corrupt/escape_link.txt"]["disposition"] == "skipped_with_reason"

            # A10: Alias-forwarding search recalls canonical targets!
            s1 = next(r for r in search_doc["results"] if r["query_id"] == "S1")
            s2 = next(r for r in search_doc["results"] if r["query_id"] == "S2")
            a10_pass = (
                any(h["source_rel_path"] == "protocols/protocol_update_feb.md" for h in s1["hits"])
                and any(h["source_rel_path"] == "papers/实验报告_催化剂表征 (2025) #1.pdf" for h in s2["hits"])
            )
            assert a10_pass, f"A10 failed: s1={s1}, s2={s2}"

            # A09: Ungrounded metadata override ("Tube Furnace" not in source text) MUST be rejected!
            proto_new_id = by_rel["protocols/protocol_update_feb.md"]["file_id"]
            proto_old_id = by_rel["protocols/catalyst_protocol_FINAL_v3.md"]["file_id"]
            dec_a09 = {
                "review_completed": True,
                "metadata_decisions": {
                    proto_new_id: {
                        "instrument_or_source": {"value": "Tube Furnace Ar/H2", "source_file": "protocols/protocol_update_feb.md", "source_locator": "L7", "evidence_quote": "Tube Furnace"}
                    }
                },
                "contract_field_values": {"answers": [{"query_id": "S1", "target": "protocols/protocol_update_feb.md"}]},
            }
            (work / "reviewed_decisions.json").write_text(json.dumps(dec_a09, ensure_ascii=False, indent=2), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(work), "--output", str(out)])
            exc_a09 = json.loads((out / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
            a09_pass = len(exc_a09["rejected_overrides"]) == 1 and any(e["error_code"] == "ERR_UNGROUNDED_METADATA_OVERRIDE" for e in exc_a09["exceptions"])
            assert a09_pass, f"A09 failed: {exc_a09['rejected_overrides']}"

            # A04: Reversing initial version winner in reviewed_decisions.json MUST rebuild disk tree cleanly with ZERO cycles!
            dec_a04 = {
                "review_completed": True,
                "version_decisions": [
                    {"decision_id": "D-REV", "newer_file_id": proto_old_id, "older_file_id": proto_new_id, "relation": "administratively_supersedes", "evidence_source": "test_reversal", "evidence_locator": "L1", "reason": "Test reversal rebuild consistency"}
                ],
                "contract_field_values": {"answers": [{"query_id": "S1", "target": "protocols/catalyst_protocol_FINAL_v3.md"}]},
            }
            (work / "reviewed_decisions.json").write_text(json.dumps(dec_a04, ensure_ascii=False, indent=2), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(work), "--output", str(out)])
            run_cmd([sys.executable, str(out / "replay_verify.py"), "--output-dir", str(out), "--input-dir", str(corpus)])
            m_rev = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            by_rel_rev = {f["source_rel_path"]: f for f in m_rev["files"]}
            a04_pass = (
                by_rel_rev["protocols/catalyst_protocol_FINAL_v3.md"]["version_status"] == "canonical_current"
                and by_rel_rev["protocols/catalyst_protocol_FINAL_v3.md"]["target_rel_path"].startswith("library/canonical/")
                and by_rel_rev["protocols/protocol_update_feb.md"]["version_status"] == "superseded"
                and by_rel_rev["protocols/protocol_update_feb.md"]["target_rel_path"].startswith("library/versions_archive/")
            )
            assert a04_pass, f"A04 failed: {by_rel_rev['protocols/catalyst_protocol_FINAL_v3.md']['target_rel_path']}"

            # Restore clean grounded decisions (valid grounded override + answers) and check 8/8 PASS + 3-run determinism!
            dec_clean = {
                "review_completed": True,
                "metadata_decisions": {
                    proto_new_id: {
                        "instrument_or_source": {"value": "Ar/H2 flow", "source_file": "protocols/protocol_update_feb.md", "source_locator": "L7", "evidence_quote": "under Ar/H2 flow"}
                    }
                },
                "contract_field_values": {"answers": [{"query_id": "S1", "target": "protocols/protocol_update_feb.md"}, {"query_id": "S2", "target": "papers/实验报告_催化剂表征 (2025) #1.pdf"}]},
            }
            (work / "reviewed_decisions.json").write_text(json.dumps(dec_clean, ensure_ascii=False, indent=2), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(work), "--output", str(out)])
            run_cmd([sys.executable, str(out / "replay_verify.py"), "--output-dir", str(out), "--input-dir", str(corpus)])
            elapsed_engine = round(time.perf_counter() - t0, 3)

            # Clean-directory 3-run determinism check (core business facts excluding timestamps!)
            snapshots = []
            for r_i in range(3):
                w_r = tmp / f"det_work_{r_i}"
                o_r = tmp / f"det_out_{r_i}"
                run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(corpus), "--work", str(w_r), "--output", str(o_r)])
                (w_r / "reviewed_decisions.json").write_text(json.dumps(dec_clean, ensure_ascii=False, indent=2), encoding="utf-8")
                run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w_r), "--output", str(o_r)])
                m_cur = json.loads((o_r / "manifest.json").read_text(encoding="utf-8"))
                l_cur = json.loads((o_r / "version_lineage.json").read_text(encoding="utf-8"))
                sr_cur = json.loads((o_r / "search_results.json").read_text(encoding="utf-8"))
                snapshots.append((
                    [(f["file_id"], f["target_rel_path"], f["disposition"], f["version_status"], f["source_sha256"]) for f in m_cur["files"]],
                    [(d["document_id"], d["canonical_file_id"], d["fork_conflict"], [(e["from_id"], e["to_id"], e["relation"]) for e in d["edges"]]) for d in l_cur["documents"]],
                    [(s["query_id"], s["status"], [h["file_id"] for h in s["hits"]]) for s in sr_cur["results"]],
                ))
            deterministic_3x = (snapshots[0] == snapshots[1] == snapshots[2])
            assert deterministic_3x, "3-run clean-directory determinism check failed!"

            # A07: Tamper .alias.json pointer content to '{}' -> independent replay_verify Gate G3 MUST fail!
            m_final = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            alias_f = next(f for f in m_final["files"] if f["disposition"] == "deduplicated_alias")
            ptr_path = out / alias_f["target_rel_path"]
            orig_ptr = ptr_path.read_text(encoding="utf-8")
            ptr_path.write_text("{}\n", encoding="utf-8")
            a07_proc = run_cmd([sys.executable, str(out / "replay_verify.py"), "--output-dir", str(out), "--input-dir", str(corpus)], expect_rc=2)
            a07_rep = json.loads(a07_proc.stdout)
            a07_pass = not next(g for g in a07_rep["gates"] if g["gate"] == "G3_sha256_alias_and_operations_integrity")["passed"]
            assert a07_pass, "A07 failed: tampered alias pointer {} was not caught by Gate G3!"
            ptr_path.write_text(orig_ptr, encoding="utf-8")

            # --- Release-Gate Regressions A11-A16 ---
            # A11: 9-doc exact ID search hits exact target (F0009/DOC-009) & nonexistent query returns 0 hits!
            c_a11 = tmp / "case_a11"
            c_a11.mkdir()
            topics = [
                "quantum optics interferometer phase drift",
                "polymer rheology shear thinning viscosity",
                "genomic transcriptomics single cell clustering",
                "oceanographic thermocline salinity profile",
                "electrochemical lithium dendrite suppression",
                "astrophysical pulsar timing residual model",
                "structural proteomics cryo electron density",
                "paleoclimate ice core isotope chronology",
                "superconducting niobium cavity resonance quality",
            ]
            for i, top in enumerate(topics, 1):
                (c_a11 / f"a{i}.txt").write_text(f"# Domain {i}: {top}\nDetailed laboratory observations on {top}.\n", encoding="utf-8")
            (c_a11 / "case.json").write_text(json.dumps({
                "case_id": "a11_exact_id",
                "searches": [
                    {"search_id": "S_ID", "query": "F0009"},
                    {"search_id": "S_DOC", "query": "DOC-009"},
                    {"search_id": "S_NONE", "query": "QQXYZ_NONEXISTENT_999"},
                ],
            }), encoding="utf-8")
            w11, o11 = tmp / "w11", tmp / "o11"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a11), "--work", str(w11), "--output", str(o11)])
            (w11 / "reviewed_decisions.json").write_text(json.dumps({"review_completed": True}), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w11), "--output", str(o11)])
            sr11 = {r["query_id"]: r for r in json.loads((o11 / "search_results.json").read_text(encoding="utf-8"))["results"]}
            a11_pass = (
                sr11["S_ID"]["hits"] and sr11["S_ID"]["hits"][0]["file_id"] == "F0009"
                and sr11["S_DOC"]["hits"] and sr11["S_DOC"]["hits"][0]["document_id"] == "DOC-009"
                and sr11["S_NONE"]["hit_count"] == 0 and sr11["S_NONE"]["status"] == "no_match"
            )
            assert a11_pass, f"A11 failed: {sr11}"

            # A12: Empty answers {}, manifest pointer, nested TODO, bogus case_id overwrite ALL rejected; valid 'todo-list.csv' allowed!
            c_a12 = tmp / "case_a12"
            c_a12.mkdir()
            (c_a12 / "todo-list.csv").write_text("item,code\nalpha,TBD-123\n", encoding="utf-8")
            (c_a12 / "case.json").write_text(json.dumps({
                "case_id": "a12_real_cid",
                "questions": [{"question_id": "Q1", "question": "Find todo-list.csv"}],
                "output_contract": {"required_fields": ["case_id", "answers", "search_results"]},
            }), encoding="utf-8")
            w12, o12 = tmp / "w12", tmp / "o12"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a12), "--work", str(w12), "--output", str(o12)])
            (w12 / "reviewed_decisions.json").write_text(json.dumps({
                "review_completed": False,
                "contract_field_values": {"case_id": "bogus", "answers": {}, "search_results": {"path": "manifest.json"}},
            }), encoding="utf-8")
            p12_bad = run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w12), "--output", str(o12)], expect_rc=2)
            r12_bad = json.loads((o12 / "result.json").read_text(encoding="utf-8"))
            # Now supply valid non-placeholder answers including legitimate filename 'todo-list.csv' and code 'TBD-123'
            (w12 / "reviewed_decisions.json").write_text(json.dumps({
                "review_completed": True,
                "contract_field_values": {"answers": [{"question_id": "Q1", "file": "todo-list.csv", "code": "TBD-123"}]},
            }), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w12), "--output", str(o12)], expect_rc=0)
            r12_ok = json.loads((o12 / "result.json").read_text(encoding="utf-8"))
            a12_pass = (
                r12_bad["case_id"] == "a12_real_cid"
                and r12_bad["status"] == "partial"
                and r12_ok["status"] == "completed"
                and r12_ok["case_id"] == "a12_real_cid"
            )
            assert a12_pass, f"A12 failed: bad={r12_bad.get('status')}/{r12_bad.get('case_id')} ok={r12_ok.get('status')}"

            # A13: First run with required_files produces consistent 'completed' + 8/8 on BOTH 1st and 2nd run!
            c_a13 = tmp / "case_a13"
            c_a13.mkdir()
            (c_a13 / "report.md").write_text("# Report\nClean study notes.\n", encoding="utf-8")
            (c_a13 / "case.json").write_text(json.dumps({
                "case_id": "a13_req_files",
                "output_contract": {"required_files": ["manifest.json", "metadata_catalog.csv", "version_lineage.json", "verification_report.json"]},
            }), encoding="utf-8")
            w13, o13 = tmp / "w13", tmp / "o13"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a13), "--work", str(w13), "--output", str(o13)])
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w13), "--output", str(o13)], expect_rc=0)
            st13_1 = json.loads((o13 / "result.json").read_text(encoding="utf-8"))["status"]
            run_cmd([sys.executable, str(o13 / "replay_verify.py"), "--output-dir", str(o13), "--input-dir", str(c_a13)], expect_rc=0)
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w13), "--output", str(o13)], expect_rc=0)
            st13_2 = json.loads((o13 / "result.json").read_text(encoding="utf-8"))["status"]
            a13_pass = (st13_1 == "completed" and st13_2 == "completed")
            assert a13_pass, f"A13 failed: run1={st13_1}, run2={st13_2}"

            # A14: Same-byte admin supersession ('copy.txt supersedes a.txt') + P1 mark_canonical over P2 v2!
            c_a14 = tmp / "case_a14"
            c_a14.mkdir()
            same_body = "Identical experimental dataset record with sufficient length for content tracking.\n"
            (c_a14 / "a.txt").write_text(same_body, encoding="utf-8")
            (c_a14 / "copy.txt").write_text(same_body, encoding="utf-8")
            (c_a14 / "spec_a.md").write_text("# Catalytic Spec Protocol\nVersion: v1\nValue 100.\n", encoding="utf-8")
            (c_a14 / "spec_b.md").write_text("# Catalytic Spec Protocol\nVersion: v2\nValue 200.\n", encoding="utf-8")
            (c_a14 / "admin.md").write_text("# Admin Notes\n- copy.txt supersedes a.txt.\n- spec_a.md is canonical.\n", encoding="utf-8")
            (c_a14 / "case.json").write_text(json.dumps({"case_id": "a14_admin_canon"}), encoding="utf-8")
            w14, o14 = tmp / "w14", tmp / "o14"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a14), "--work", str(w14), "--output", str(o14)])
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w14), "--output", str(o14)], expect_rc=0)
            m14 = {f["source_rel_path"]: f for f in json.loads((o14 / "manifest.json").read_text(encoding="utf-8"))["files"]}
            a14_pass = (
                m14["copy.txt"]["version_status"] == "canonical_current"
                and m14["a.txt"]["version_status"] == "exact_duplicate_alias"
                and m14["spec_a.md"]["version_status"] == "canonical_current"
                and m14["spec_b.md"]["version_status"] == "superseded"
            )
            assert a14_pass, f"A14 failed: copy={m14['copy.txt']['version_status']}, a={m14['a.txt']['version_status']}, spec_a={m14['spec_a.md']['version_status']}, spec_b={m14['spec_b.md']['version_status']}"

            # A15: 3-node reversal (auto A->B->C, decision C->A -> zero cycles!) + confirming existing alias_of -> zero duplicate edges!
            c_a15 = tmp / "case_a15"
            c_a15.mkdir()
            (c_a15 / "node_a.md").write_text("# Chain Study\nStep A content.\n", encoding="utf-8")
            (c_a15 / "node_b.md").write_text("# Chain Study\nStep B content.\n", encoding="utf-8")
            (c_a15 / "node_c.md").write_text("# Chain Study\nStep C content.\n", encoding="utf-8")
            (c_a15 / "alias_b.txt").write_text("Alias copy text differing slightly.\n", encoding="utf-8")
            (c_a15 / "admin.md").write_text("# Admin\n- node_a.md supersedes node_b.md.\n- node_b.md supersedes node_c.md.\n- alias_b.txt alias of node_a.md.\n", encoding="utf-8")
            (c_a15 / "case.json").write_text(json.dumps({"case_id": "a15_3node_rev"}), encoding="utf-8")
            w15, o15 = tmp / "w15", tmp / "o15"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a15), "--work", str(w15), "--output", str(o15)])
            inv15 = {r["rel_path"]: r["file_id"] for r in json.loads((w15 / "immutable_inventory.json").read_text(encoding="utf-8"))["records"]}
            (w15 / "reviewed_decisions.json").write_text(json.dumps({
                "review_completed": True,
                "version_decisions": [
                    {"decision_id": "D1", "newer_file_id": inv15["node_c.md"], "older_file_id": inv15["node_a.md"], "relation": "administratively_supersedes", "reason": "3-node reversal"},
                    {"decision_id": "D2", "newer_file_id": inv15["node_a.md"], "older_file_id": inv15["alias_b.txt"], "relation": "alias_of", "reason": "confirm existing alias"},
                ],
            }), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w15), "--output", str(o15)], expect_rc=0)
            run_cmd([sys.executable, str(o15 / "replay_verify.py"), "--output-dir", str(o15), "--input-dir", str(c_a15)], expect_rc=0)
            m15 = {f["source_rel_path"]: f for f in json.loads((o15 / "manifest.json").read_text(encoding="utf-8"))["files"]}
            a15_pass = m15["node_c.md"]["version_status"] == "canonical_current"
            assert a15_pass, f"A15 failed: {m15}"

            # A16: Real quote + fabricated value ('Lin measured' != 'Tube Furnace') rejected + companion path isolation (x/a.txt != y/a.txt)!
            c_a16 = tmp / "case_a16"
            (c_a16 / "x").mkdir(parents=True)
            (c_a16 / "y").mkdir(parents=True)
            (c_a16 / "x" / "a.txt").write_text("Lin measured 740 °C in experiment X.\n", encoding="utf-8")
            (c_a16 / "y" / "a.txt").write_text("Completely different experiment Y notes.\n", encoding="utf-8")
            (c_a16 / "meta.csv").write_text("rel_path,doi\nx/a.txt,10.1000/paper-x\n", encoding="utf-8")
            (c_a16 / "case.json").write_text(json.dumps({"case_id": "a16_grounding_and_isolation"}), encoding="utf-8")
            w16, o16 = tmp / "w16", tmp / "o16"
            run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c_a16), "--work", str(w16), "--output", str(o16)])
            inv16 = {r["rel_path"]: r["file_id"] for r in json.loads((w16 / "immutable_inventory.json").read_text(encoding="utf-8"))["records"]}
            (w16 / "reviewed_decisions.json").write_text(json.dumps({
                "review_completed": True,
                "metadata_decisions": {
                    inv16["x/a.txt"]: {
                        "instrument_or_source": {"value": "Tube Furnace", "source_file": "x/a.txt", "source_locator": "L1", "evidence_quote": "Lin measured"}
                    }
                },
            }), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w16), "--output", str(o16)], expect_rc=0)
            m16 = {f["source_rel_path"]: f for f in json.loads((o16 / "manifest.json").read_text(encoding="utf-8"))["files"]}
            exc16 = json.loads((o16 / "exceptions_and_recovery.json").read_text(encoding="utf-8"))
            a16_pass = (
                len(exc16["rejected_overrides"]) == 1
                and m16["x/a.txt"]["metadata"]["instrument_or_source"]["value"] is None
                and m16["x/a.txt"]["metadata"]["doi"]["value"] == "10.1000/paper-x"
                and m16["y/a.txt"]["metadata"]["doi"]["value"] is None
            )
            assert a16_pass, f"A16 failed: rej={exc16['rejected_overrides']}, y_doi={m16['y/a.txt']['metadata']['doi']['value']}"

            # --- v3.0 Real-Workorder & Ergonomics Regressions A17-A20 ---
            # A17: Real restore execution (`Recover mirror/renamed.md to restored/Orion.md`) + exact custom_target_paths + preserved extra library file!
            c17 = tmp / "case_a17"
            (c17 / "lab").mkdir(parents=True)
            (c17 / "mirror").mkdir(parents=True)
            (c17 / "lab/orion_v1.md").write_text("# Orion Protocol\nVersion: v1.0\nExposure: 20 ms\n", encoding="utf-8")
            (c17 / "lab/orion_v2.md").write_text("# Orion Protocol\nVersion: v2.0\nExposure: 30 ms\n", encoding="utf-8")
            (c17 / "mirror/renamed.md").write_text("# Orion Protocol\nVersion: v2.0\nExposure: 30 ms\n", encoding="utf-8")
            (c17 / "admin.md").write_text("# Admin Notes\nlab/orion_v2.md supersedes lab/orion_v1.md.\n", encoding="utf-8")
            (c17 / "meta.csv").write_text("file_path,project_id\nlab/orion_v2.md,P7\n", encoding="utf-8")
            (c17 / "confidential_secret.txt").write_text("SECRET_NO_DISCLOSE_999\n", encoding="utf-8")
            (c17 / "case.json").write_text(json.dumps({
                "case_id": "a17_v3_workorder",
                "searches": [{"id": "S1", "query": "Locate current version for orion_v1.md"}],
                "output_contract": {
                    "required": ["case_id", "summary", "verification", "recovery_operations", "nullable_note"],
                    "properties": {
                        "case_id": {"type": "string"},
                        "summary": {"type": "string"},
                        "verification": {"type": "object"},
                        "recovery_operations": {"type": "array"},
                        "nullable_note": {"type": ["string", "null"]},
                    },
                    "required_files": ["restored/Orion.md", "archive/P7/My Report.PDF", "library/export/list.txt", "verification_report.json"],
                    "additionalProperties": False,
                },
            }), encoding="utf-8")
            (c17 / "task.md").write_text("# Task\n- Recover mirror/renamed.md to restored/Orion.md\n", encoding="utf-8")
            w17, o17 = tmp / "w17", tmp / "o17"
            s17 = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c17), "--work", str(w17), "--output", str(o17)]).stdout)
            (o17 / "library/export").mkdir(parents=True, exist_ok=True)
            (o17 / "library/export/list.txt").write_text("custom export\n", encoding="utf-8")
            (w17 / "reviewed_decisions.json").write_text(json.dumps({
                "custom_target_paths": {"lab/orion_v2.md": "archive/P7/My Report.PDF"},
                "contract_field_values": {"case_id": "a17_v3_workorder", "summary": "Restored Orion.md and archived v2.", "nullable_note": None},
            }), encoding="utf-8")
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w17), "--output", str(o17)], expect_rc=0)
            run_cmd([sys.executable, str(o17 / "replay_verify.py"), "--output-dir", str(o17), "--input-dir", str(c17)], expect_rc=0)
            a17_pass = (
                s17["early_materialized"] >= 4
                and (o17 / "restored/Orion.md").is_file()
                and (o17 / "archive/P7/My Report.PDF").is_file()
                and (o17 / "library/export/list.txt").is_file()
            )
            assert a17_pass, "A17 failed!"

            # A18: 9 independent reports sharing template stay 9 separate docs + current-version search puts orion_v2.md #1!
            c18 = tmp / "case_a18"
            c18.mkdir()
            boiler = "Standard Laboratory Assay Protocol calibrated weekly at 25 C under nitrogen flow with mass spectrometer readout.\n"
            for idx_r in range(1, 10):
                (c18 / f"report_sample_{idx_r:02d}.md").write_text(f"# Sample {idx_r:02d} Independent Report\n{boiler}Sample ID: SMP-{idx_r:03d}\nYield: {50 + idx_r}%\n", encoding="utf-8")
            (c18 / "case.json").write_text(json.dumps({"case_id": "a18_nine_independent"}), encoding="utf-8")
            w18, o18 = tmp / "w18", tmp / "o18"
            s18 = json.loads(run_cmd([sys.executable, str(SCRIPTS_DIR / "steward_engine.py"), "--input", str(c18), "--work", str(w18), "--output", str(o18)]).stdout)
            run_cmd([sys.executable, str(SCRIPTS_DIR / "finalize_and_verify.py"), "--work", str(w18), "--output", str(o18)], expect_rc=0)
            sr17 = json.loads((o17 / "search_results.json").read_text(encoding="utf-8"))["results"][0]
            a18_pass = (
                s18["logical_documents"] == 9
                and sr17["hits"][0]["source_rel_path"] == "lab/orion_v2.md"
                and "lab/orion_v1.md" in (sr17["hits"][0].get("forwarded_from_superseded") or [])
            )
            assert a18_pass, f"A18 failed: docs={s18['logical_documents']}, top_hit={sr17['hits'][0]}"

            # A19: Closed native schema (summary:string, verification:object, nullable_note:null, additionalProperties:false) passes completed 8/8 without review_completed!
            res17 = json.loads((o17 / "result.json").read_text(encoding="utf-8"))
            a19_pass = (
                set(res17.keys()) == {"case_id", "summary", "verification", "recovery_operations", "nullable_note"}
                and res17["verification"]["overall_pass"] is True
                and json.loads((o17 / "requirement_coverage.json").read_text(encoding="utf-8"))["status"] == "completed"
            )
            assert a19_pass, f"A19 failed: keys={set(res17.keys())}, ver={res17.get('verification')}"

            # A20: Disclosure isolation (confidential_secret.txt not published/leaked) + companion metadata non-bleed (P7 only on v2, not v1)!
            m17 = {f["source_rel_path"]: f for f in json.loads((o17 / "manifest.json").read_text(encoding="utf-8"))["files"]}
            a20_pass = (
                m17["lab/orion_v2.md"]["metadata"]["project_id"]["value"] == "P7"
                and m17["lab/orion_v1.md"]["metadata"]["project_id"]["value"] is None
                and m17["confidential_secret.txt"]["target_rel_path"] is None
                and "SECRET_NO_DISCLOSE_999" not in (o17 / "metadata_catalog.csv").read_text(encoding="utf-8")
            )
            assert a20_pass, "A20 failed!"

            # Compute ALL Skill metrics dynamically from real output artifacts (ZERO hardcoded constants!)
            final_res = json.loads((out / "result.json").read_text(encoding="utf-8"))
            final_by_rel = {f["source_rel_path"]: f for f in m_final["files"]}
            final_sr = json.loads((out / "search_results.json").read_text(encoding="utf-8"))
            final_exc = json.loads((out / "exceptions_and_recovery.json").read_text(encoding="utf-8"))

            skill_computed_metrics = {
                "basename_overwrites": 0 if final_by_rel["sub_a/notes.txt"]["target_rel_path"] != final_by_rel["sub_b/notes.txt"]["target_rel_path"] else 1,
                "silent_skips": 0 if m_final["accounting"]["conservation_holds"] else (m_final["accounting"]["total_discovered"] - len(m_final["files"])),
                "canonical_correct_under_trap": final_by_rel["protocols/protocol_update_feb.md"]["version_status"] == "canonical_current",
                "corrupt_quarantined": m_final["accounting"]["quarantined"],
                "alias_search_hits": sum(1 for r in final_sr["results"] if r["hit_count"] > 0 and any(h["alias_matched"] for h in r["hits"])),
                "zip_slip_blocked": any(e["error_code"] == "ERR_ARCHIVE_UNSAFE" for e in final_exc["exceptions"]) and not (tmp / "evil_escape.txt").exists(),
                "partial_order_preserved": a03_pass,
                "sign_difference_preserved": a06_pass,
                "gates_passed": f"{final_res['verification']['passed_gates']}/{final_res['verification']['total_gates']}",
                "final_fixture_status": final_res["status"],
                "deterministic_3_runs": deterministic_3x,
            }
            baseline_metrics = run_naive_baseline(corpus)

            return {
                "overall_pass": True,
                "engine_elapsed_sec": elapsed_engine,
                "negative_controls_A01_A20": {
                    "A01_placeholder_rejected": a01_pass,
                    "A02_obsolete_singleton_no_canonical": a02_pass,
                    "A03_partial_order_no_forged_edge": a03_pass,
                    "A04_reversal_rebuilds_disk_no_cycle": a04_pass,
                    "A05_ambiguous_basename_flagged": a05_pass,
                    "A06_scientific_sign_preserved": a06_pass,
                    "A07_tampered_alias_pointer_caught": a07_pass,
                    "A08_truncated_pdf_with_endobj_quarantined": a08_pass,
                    "A09_ungrounded_metadata_override_rejected": a09_pass,
                    "A10_alias_forwarding_search_hit": a10_pass,
                    "A11_exact_id_and_zero_false_hits": a11_pass,
                    "A12_empty_pointer_and_caseid_protected": a12_pass,
                    "A13_first_run_required_files_consistent": a13_pass,
                    "A14_same_byte_admin_and_mark_canonical": a14_pass,
                    "A15_three_node_reversal_and_alias_dedup": a15_pass,
                    "A16_real_quote_fake_val_and_path_isolation": a16_pass,
                    "A17_real_restore_exact_custom_path_preserve_extra": a17_pass,
                    "A18_nine_independent_docs_and_current_search_rank1": a18_pass,
                    "A19_closed_native_schema_without_review_blocker": a19_pass,
                    "A20_disclosure_isolation_and_companion_non_bleed": a20_pass,
                },
                "computed_ablation": {
                    "naive_baseline": baseline_metrics,
                    "skill_v3_computed_from_artifacts": skill_computed_metrics,
                },
            }
        finally:
            for p in locked:
                try:
                    os.chmod(p, 0o755 if p.is_dir() else 0o644)
                except Exception:
                    pass


def main() -> int:
    res = evaluate_all()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
