"""Behavioral tests. Expected values, byte digests and coordinates come from the fixtures."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from doc_extract import (audit_input_library, parse_case_workorder, validate_output_contract,
                         safe_output, strict_loads, write_sha256sums)
from integrity import finalize
from preview import render, check_previews


class SourceTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.base = Path(box.name).resolve()
        self.root = self.base / "input"
        self.work = self.base / "work"
        self.out = self.base / "out"
        for p in (self.root, self.work, self.out):
            p.mkdir()

    def put(self, path, text):
        p = self.root / path
        p.parent.mkdir(exist_ok=True)
        p.parent.chmod(0o755)
        p.write_text(text, encoding="utf8")
        p.chmod(0o644)
        return p

    def audit(self):
        return audit_input_library(self.root, work_dir=self.work)

    def test_policy_closure_across_table_and_hash_and_extensions(self):
        value = "OMEGA_CANARY_816"
        for path in ["clean.md", "other.txt", "hidden.pdf"]:
            self.put(path, "# " + value + "\n")
        self.put("metadata.csv", "File Path,Authorized For Disclosure,title\nother.txt,false,ROW_CANARY\n")
        a = self.audit()
        self.assertNotIn(value, json.dumps(a))
        self.assertNotIn("ROW_CANARY", json.dumps(a))
        self.assertEqual({d["extraction_status"] for d in a["documents"]}, {"withheld"})
        self.assertEqual(len(a["manifest_6dim"]["dimensions"]["4_duplicate_files"]["exact_sha256_groups"]), 1)

    def test_owner_archive_is_not_permission_to_disclose(self):
        self.put("a.md", "Private_marker_07").chmod(0o400)
        self.put("copy.txt", "Private_marker_07")
        self.put("secret.md", "DO NOT DISCLOSE\nOwner_Only_88").chmod(0o600)
        self.put("other/p.txt", "Only_in_folder_54").parent.chmod(0o700)
        a = self.audit()
        for v in ("Private_marker_07", "Owner_Only_88", "Only_in_folder_54"):
            self.assertNotIn(v, json.dumps(a))
        signals = {d["rel_path"]: d["signals"]["owner_archive_only"] for d in a["documents"]}
        self.assertEqual(signals, {"a.md": True, "copy.txt": False, "secret.md": False, "other/p.txt": False})

    def test_office_cache_integrity_and_denied_reinspection(self):
        f = self.root / "a.docx"
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("word/document.xml", "<document><body><p><r><t>QuartzTest17</t></r></p></body></document>")
        f.chmod(0o644)
        self.assertIn("QuartzTest17", json.dumps(self.audit()))
        cp = self.work / "_extract_cache.json"
        cp.write_text(cp.read_text().replace("QuartzTest17", "Forged"))
        self.assertIn("QuartzTest17", json.dumps(self.audit()))
        self.put("case.json", '{"files":[{"file":"a.docx","authorized_for_disclosure":false}]}')
        self.assertNotIn("QuartzTest17", json.dumps(self.audit()) + cp.read_text())

    def test_join_by_unique_id_and_conflicting_sources(self):
        self.put("sub/real.md", "Document ID: DOC3\nOperator: Mei\nAuthor: Wu\n")
        self.put("crosswalk.csv", "doc_id,author,instrument\nDOC3,Chen,Delta\n")
        self.put("wrong.csv", "file_path,title\nelsewhere/real.md,Wrong_title\n")
        d = next(d for d in self.audit()["documents"] if d["filename"] == "real.md")
        m = d["metadata_provenance"]
        self.assertEqual(m["instrument"]["value"], "Delta")
        self.assertEqual(m["instrument"]["source_locator"], "L2")
        self.assertEqual(m["operator"]["value"], "Mei")
        self.assertEqual(m["authors"]["value"], "Wu")
        self.assertEqual(m["authors"]["review_status"], "conflict")
        self.assertNotIn("title", m)

    def test_directional_ruling_and_renamed_alias(self):
        self.put("old.md", "Status: Approved\nrate: 2.0e-4 mV\n")
        for path in ("z.md", "a.md"):
            self.put(path, "rate: 3.5 mV\n")
        self.put("bulletin.md", "old.md is superseded by z.md.\na.md is an alias of z.md.\n")
        a = self.audit()
        roles = a["version_authority"]
        self.assertEqual(roles["old.md"]["superseded_by"], "z.md")
        self.assertEqual(roles["a.md"]["canonical_path"], "z.md")
        diff = a["manifest_6dim"]["dimensions"]["5_version_diffs"]["pairwise_diffs"][0]
        self.assertEqual(diff["to_file"], "z.md")
        self.assertEqual(diff["parameter_changes"][0]["from"], "2.0e-4 mV")

    def test_ambiguous_filename_and_contradictory_notes(self):
        for file in ("a/item.md", "b/item.md", "tool.md"):
            self.put(file, "Observation " + file)
        self.put("admin.txt", "item.md is canonical.\ntool.md is canonical.\n")
        self.put("bulletin.md", "tool.md was retracted.\n")
        a = self.audit()
        self.assertEqual(set(a["version_authority"]), {"tool.md"})
        self.assertEqual(a["version_authority"]["tool.md"]["role"], "conflict")
        self.assertTrue(any("Ambiguous" in e["detail"] for e in a["exceptions"]))

    def test_overlay_valid_locator_and_false_reversal(self):
        self.put("a.md", "older")
        self.put("b.md", "newer")
        self.put("admin.md", "b.md replaces a.md")
        p = self.work / "version_decisions.json"
        p.write_text(json.dumps([dict(canonical="b.md", supersedes=["a.md"], evidence="admin.md[L1]")]))
        self.assertEqual(self.audit()["version_authority"]["b.md"]["source"], "adjudicated_overlay")
        for loc in ("L1", "L2"):
            p.write_text(json.dumps([dict(canonical="a.md", supersedes=["b.md"], evidence=f"admin.md[{loc}]")]))
            a = self.audit()
            self.assertEqual(a["version_authority"]["a.md"]["role"], "superseded_or_retracted")
            self.assertIn("WARN_VERSION_REVIEW", [e["code"] for e in a["exceptions"]])

    def test_task_questions_searches_and_operations(self):
        self.put("case.json", json.dumps({"case_id": 0, "questions": [], "workorder": {
            "searches": {"gain": "gain_dB"}, "questions": [{"id":0,"question":"gain?"}],
            "operations": [{"action":"recover","source":"/input/b.md","target":"/app/output/clean/b.md"}]}}))
        self.put("task.md", "## Instructions\n1. List all sources.\n1. (Q1) 哪些值？ (quote both)\nQ2: Compare results.\n")
        w = parse_case_workorder(self.root)
        self.assertEqual(w["case_id"], 0)
        self.assertEqual([q["id"] for q in w["explicit_questions"]], ["0", "Q1", "Q2"])
        self.assertEqual([q["id"] for q in w["searches"]], ["gain"])
        self.assertEqual(w["required_operations"], [{"op":"restore","src":"b.md","dst":"clean/b.md"}])

    def test_unsafe_files_and_colliding_roots(self):
        self.put("locked.md", "blocked").chmod(0)
        (self.root / "loop").symlink_to("loop")
        (self.root / "escape").symlink_to(self.out)
        os.mkfifo(self.root / "pipe")
        self.assertTrue(all(not d["hash_verified"] for d in self.audit()["documents"]))
        (self.out / "linked").symlink_to(self.root)
        for rel in (".", "", "/abs", "../file", "linked/new.txt", "C:/file", "a//b"):
            with self.assertRaises(ValueError):
                safe_output(self.out, rel)
        with self.assertRaises(ValueError):
            audit_input_library(self.root, work_dir=self.root / "child")

    def test_native_contract_shapes_and_ids(self):
        for c in ({"title":"string","type":"string"}, ["title", {"name":"type","type":"string"}],
                  {"required_fields":[{"name":"title","type":"string"},"type"]},
                  {"required":["type","title"],"properties":{"type":{"type":"string"}}}):
            w = {"case_id": 0, "output_contract": c}
            self.assertTrue(validate_output_contract({"case_id":0,"title":"TBD","type":"note"},w)["pass"])
            self.assertFalse(validate_output_contract({"case_id":0,"type":"note"},w)["pass"])
            self.assertFalse(validate_output_contract({"case_id":False,"title":"TBD","type":"note"},w)["pass"])

    def test_nested_schema_all_items_refs_and_json_type_equality(self):
        c = {"type":"object","additionalProperties":False,"required":["measurements"],
             "properties":{"case_id":{"const":"a"},"measurements":{"type":"array","minItems":1,
             "items":{"$ref":"#/$defs/value"}}}, "$defs":{"value":{"oneOf":[{"type":"integer"},{"enum":["unknown"]}]}}}
        def ok(values, **other):
            return validate_output_contract(dict(case_id="a",measurements=values,**other),
                                            dict(case_id="a",output_contract=c))["pass"]
        self.assertTrue(ok([1.0, "unknown"]))
        self.assertFalse(ok([1]*100+[True]))
        self.assertFalse(ok(["unknown"], other=3))
        self.assertFalse(ok([]))

    def test_corrupt_controls_and_strict_json(self):
        for value in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e309}', '{"a":-Infinity}'):
            with self.assertRaises(ValueError):
                strict_loads(value)
        self.put("case.json", "[]")
        w = parse_case_workorder(self.root)
        self.assertFalse(validate_output_contract(dict(case_id="input", status="completed", items=[1]),w)["pass"])
        self.assertFalse(validate_output_contract({},dict(case_id="a",output_contract={"type":"object","properties":{},"additionalProperties":False}))["pass"])

    def test_seal_replay_and_independent_mutations(self):
        f = self.put("line\nbreak.txt", "Orchid")
        sha = hashlib.sha256(b"Orchid").hexdigest()
        self.put("case.json", '{"case_id":"a"}')
        (self.root / "pair.txt").symlink_to(f)
        self.put("hidden", "private").chmod(0)
        a = self.audit()
        out = self.out
        (out / "library_manifest.json").write_text(json.dumps(a["manifest_6dim"]))
        (out / "operations_log.json").write_text('[]')
        (out / "result.json").write_text('{"case_id":"a"}')
        pin = out / "INPUT_SHA256SUMS.txt"
        write_sha256sums([(sha, f.name),(sha, "pair.txt")], pin)
        with self.assertRaises(ValueError):
            write_sha256sums([], pin)
        finalize(out, "audit_report.json", dict(overall_pass=True, hard_errors=[]))
        def run():
            return subprocess.run([sys.executable,"-B",str(out / "replay_verify.py"),"--input-dir",str(self.root)],
                                  capture_output=True,timeout=10).returncode
        self.assertEqual(run(), 0)
        addition = self.put("addition", "new source")
        self.assertNotEqual(run(), 0)
        addition.unlink()
        self.assertEqual(run(), 0)
        (self.root / "hidden").chmod(0o600)
        self.assertNotEqual(run(), 0)
        (self.root / "hidden").chmod(0)
        link = self.root / "pair.txt"
        link.unlink()
        link.symlink_to(f.name)
        self.assertNotEqual(run(), 0)
        link.unlink()
        link.symlink_to(f)
        self.assertEqual(run(), 0)
        result = out / "result.json"
        mode = result.stat().st_mode & 0o777
        result.chmod(mode ^ 0o040)
        self.assertNotEqual(run(), 0)
        result.chmod(mode)
        extra = out / "extra.txt"
        extra.write_text("undocumented")
        self.assertNotEqual(run(), 0)
        extra.unlink()
        (self.root / "case.json").write_text("{}")
        self.assertNotEqual(run(), 0)
        (self.root / "case.json").write_text('{"case_id":"a"}')
        (out / "SHA256SUMS.txt").write_text("")
        self.assertNotEqual(run(), 0)

    def test_unavailable_renderer_and_unrelated_pdf(self):
        (self.out / "a.svg").write_text("<svg/>")
        (self.out / "a.pdf").write_bytes(b"%PDF-fake")
        with patch("preview.shutil.which", return_value=None):
            item = render(self.out, "a.svg")
        self.assertEqual(item["status"], "unavailable")
        self.assertTrue(check_previews(self.out, [item]))
        self.assertTrue(check_previews(self.out, [dict(item, status="ok", pdf_preview="a.pdf")]))

    def test_nested_global_and_directory_restrictions(self):
        self.put("private/record.md", "# Fixture_X81")
        for spec in [{"restricted_files":["private/"]}, {"disclosure_prohibited":True},
                     {"disclosure_policy":{"prohibited_files":["private/record.md"]}},
                     {"authorized_for_disclosure":False},
                     {"files":[{"path":"private/record.md","permission":{"authorized_for_disclosure":False}}]}]:
            self.put("case.json", json.dumps(spec))
            self.assertNotIn("Fixture_X81", json.dumps(self.audit()))

    def test_malformed_disguised_text_and_hidden_notice(self):
        self.put("stable.txt", "intact")
        self.put("bad.pdf", "\ufeff" + "a"*1020 + "照\nDO NOT DISCLOSE")
        self.put("tail.csv", 'a,b\n1,"' + 'x'*8192 + 'DISCLOSURE_PROHIBITED')
        (self.root / "broken.pdf").write_bytes(b"\xff\xfe\x11")
        docs = {d["rel_path"]: d for d in self.audit()["documents"]}
        self.assertEqual(docs["stable.txt"]["full_text"], "intact")
        self.assertEqual(docs["bad.pdf"]["extraction_status"], "withheld")
        self.assertEqual(docs["tail.csv"]["extraction_status"], "withheld")
        self.assertFalse(docs["broken.pdf"]["extract_ok"])

    def test_late_and_multi_clause_rulings(self):
        self.put("admin.md", "Obsolete status\n"*30 + "b.md was replaced by a.md. c.md is canonical.\n")
        for name in ("a.md", "b.md", "c.md"):
            self.put(name, name)
        a = self.audit()["version_authority"]
        self.assertEqual(a["c.md"]["role"], "canonical_current")
        self.assertEqual(a["b.md"]["superseded_by"], "a.md")
        self.assertEqual(a["a.md"]["evidence"], "admin.md[L31]")

    def test_closed_shorthand(self):
        for key in ("fields","required_fields"):
            wo = dict(case_id="a", output_contract={key:["title"], "additionalProperties":False})
            self.assertTrue(validate_output_contract({"case_id":"a", "title":"title"},wo)["pass"])
            self.assertFalse(validate_output_contract({"case_id":"a", "title":"title","x":2},wo)["pass"])

    def test_prevent_previewing_protected_copy(self):
        self.put("p.svg", "<svg/>").chmod(0o400)
        (self.out / "p.svg").write_text("<svg/>")
        (self.out / "library_manifest.json").write_text(json.dumps(self.audit()["manifest_6dim"]))
        with self.assertRaises(ValueError):
            render(self.out, "p.svg")

    def test_protected_identifier_in_native_report_is_detected_without_echo(self):
        from integrity import verify_inputs
        f = self.put("notes.md","DO NOT DISCLOSE\nCode: Signal_73_xyz")
        a = self.audit()
        (self.out / "library_manifest.json").write_text(json.dumps(a["manifest_6dim"]))
        write_sha256sums([(hashlib.sha256(f.read_bytes()).hexdigest(),f.name)], self.out/"INPUT_SHA256SUMS.txt")
        self.assertFalse(verify_inputs(a,self.out))
        (self.out / "result.json").write_text('{"summary":"Signal_73_xyz"}')
        errors = verify_inputs(a,self.out)
        self.assertTrue(errors)
        self.assertNotIn("Signal_73_xyz", json.dumps([a,errors]))
