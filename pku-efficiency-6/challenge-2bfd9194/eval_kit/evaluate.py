#!/usr/bin/env python3
"""Local black-box acceptance and mutation checks. No production imports or network."""
import csv
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / "scripts"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class Repair(unittest.TestCase):
    """Independent fixtures, including a numeric case ID, two versions and a mirror."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inp, self.work, self.out = [self.root / n for n in ("input", "work", "output")]
        self.inp.mkdir()
        self.work.mkdir()
        self.out.mkdir()
        self.args = ["--input", self.inp, "--work", self.work, "--output", self.out]
        self.case = {
            "case_id": 0,
            "output_contract": {"type": "object", "required": ["case_id", "status", "summary"],
                                "additionalProperties": False,
                                "properties": {"case_id": {"type": "integer"}, "status": {"type": "string"},
                                               "summary": {"type": "string"}}},
            "searches": {"S1": "current version for old.md", "S2": "exposure time"},
            "required_operations": [
                dict(action="recover", source="current.md", destination="clean/资料 File.MD"),
                dict(op="alias", src="mirror.md", dst="links/exact", canonical="clean/资料 File.MD")
            ]
        }
        self.current = ("# Calibration\nOperator: Liu\nVersion: 2\nexposure_time: 35 ms\n"
                        "laser_power: 12.5 mW\nconcentration: 5 ml\nvoltage: 2.3e-4 mV\n").encode()
        (self.inp / "current.md").write_bytes(self.current)
        (self.inp / "mirror.md").write_bytes(self.current)
        (self.inp / "old.md").write_text("# Calibration\nVersion: 1\nexposure_time: 20 ms\n"
                                         "laser_power: 10 mW\nconcentration: 1 mg\n", encoding="utf-8")
        (self.inp / "admin.md").write_text("# Authority\ncurrent.md supersedes old.md.\n", encoding="utf-8")
        (self.inp / "task.md").write_text("Archive this library.\n", encoding="utf-8")
        self.ops = [dict(op="alias", src="mirror.md", dst="links/exact", canonical="clean/资料 File.MD"),
                    dict(op="restore", src="current.md", dst="clean/资料 File.MD"),
                    dict(op="copy", src="old.md", dst="history/old.md"),
                    dict(op="copy", src="admin.md", dst="clean/admin.md")]
        self.plan = dict(operations=self.ops, version_decisions=[
            dict(canonical="current.md", supersedes=["old.md"], evidence="admin.md[L2]")],
            metadata_overrides={"current.md": {"version_marker": dict(value="2", source_locator="L3")}})
        self.alias = self.out / "links/exact"
        self.native = self.out / "result.json"
        self.result = {"case_id": 0, "status": "completed", "summary": "Recovered current file and replaced the mirror."}

    def cli(self, script, *args, success=True):
        command = [sys.executable, "-B", CLI / script, *args]
        proc = subprocess.run(command, env=dict(os.environ, TMPDIR=str(self.root), PYTHONDONTWRITEBYTECODE="1"),
                              capture_output=True, text=True, timeout=30)
        diagnostic = f"{script} {proc.returncode}\n{proc.stdout[:1200]}\n{proc.stderr[:1200]}"
        self.assertNotIn("Traceback", proc.stderr, diagnostic)
        self.assertEqual(proc.returncode == 0, success, diagnostic)
        return proc.stdout

    def inspect(self, *args):
        write(self.inp / "case.json", self.case)
        self.cli("inspect_library.py", *self.args, *args)

    def apply(self, success=True):
        plan = self.work / "plan.json"
        write(plan, self.plan)
        return self.cli("lib_ops.py", "apply-plan", *self.args, "--plan", plan, success=success)

    def audit(self, success=True):
        return self.cli("audit_output.py", *self.args, success=success)

    def replay(self, success=True):
        return self.cli(self.out / "replay_verify.py", "--output-dir", self.out, "--input-dir", self.inp, success=success)

    def deliver(self):
        self.inspect()
        self.apply()
        write(self.native, self.result)
        before = self.native.read_bytes()
        self.audit()
        self.assertEqual(self.native.read_bytes(), before)
        self.replay()

    def test_draft_maps_groups_owner_and_exact_unpack_root(self):
        self.case.pop("required_operations")
        with zipfile.ZipFile(self.inp/"in.zip","w") as z:
            z.writestr("report.md","new")
        (self.inp/"private.md").write_text("private")
        (self.inp/"private.md").chmod(0o600)
        (self.inp/"task.md").write_text(
            "Organize \x60current.md\x60 and \x60admin.md\x60 under \x60live/\x60.\n"
            "Unpack \x60in.zip\x60 to \x60bulk/\x60.\n"
            "Flag \x60old.md\x60 with \x60.md\x60 extension and copy it.\n"
            "Archive \x60private.md\x60 at \x60owner/kept.md\x60 preserving \x600600\x60.")
        self.inspect()
        by_src = {r["src"]:r.get("dst") for r in read(self.work / "plan_draft.json")["operations"]}
        self.assertNotEqual(by_src["old.md"], ".md")
        self.assertEqual(by_src["current.md"], "live/current.md")
        self.assertEqual(by_src["admin.md"], "live/admin.md")
        self.assertEqual(by_src["in.zip"], "bulk")
        self.assertEqual(by_src["private.md"], "owner/kept.md")

    def test_two_path_prose_suggestions_are_review_only(self):
        self.case.pop("required_operations")
        (self.inp / "task.md").write_text(
            "Restore \x60current.md\x60 to \x60library/latest.md\x60.\n"
            "Create an alias for \x60mirror.md\x60 at \x60link/pointer.json\x60.\n"
            "Never copy \x60old.md\x60 to \x60library/latest.md\x60.")
        self.inspect()
        ops = read(self.work / "plan_draft.json")["operations"]
        by_src = {r["src"]:r for r in ops}
        self.assertEqual(by_src["current.md"]["op"], "restore")
        self.assertEqual(by_src["mirror.md"]["canonical"], "library/latest.md")
        self.assertNotEqual(by_src["old.md"]["dst"], "library/latest.md")
        self.assertFalse((self.out / "library").exists())

    def test_recovery_alias_role_metadata_and_real_search(self):
        self.deliver()
        p = read(self.alias)
        self.assertEqual(p["canonical_target"], "clean/资料 File.MD")
        self.assertEqual((self.out / p["canonical_target"]).read_bytes(), self.current)
        self.assertEqual(p["canonical_sha256"], digest(self.current))
        self.assertEqual(p["original_sha256"], digest(self.current))
        self.assertFalse((self.out / "links/exact.alias.json").exists())
        m = read(self.out / "library_manifest.json")["dimensions"]
        self.assertEqual(m["5_version_diffs"]["version_authority"]["old.md"]["superseded_by"], "current.md")
        with (self.out / "metadata_catalog.csv").open(encoding="utf-8", newline="") as f:
            row = next(r for r in csv.DictReader(f) if r["input_path"] == "current.md")
        self.assertEqual(row["operator"], "Liu")
        self.assertEqual(row["authors"], "")
        self.assertIn("version_marker@current.md[L3]", row["provenance_sources"])
        searches = read(self.out / "search_results.json")
        self.assertEqual([s["id"] for s in searches], ["S1", "S2"])
        self.assertEqual([s["hits"][0]["src"] for s in searches], ["current.md", "current.md"])
        self.assertEqual(searches[1]["hits"][0]["locator"], "L4")
        self.assertEqual(len({r["sha256"] for r in searches[1]["hits"]}), len(searches[1]["hits"]))

    def test_diff_and_bounded_target_read(self):
        self.inspect()
        out = self.cli("lib_ops.py", "diff", "--input", self.inp, "--a", "old.md", "--b", "current.md")
        changes = {r["parameter"]: (r["from"], r["to"]) for r in json.loads(out)["parameter_changes"]}
        self.assertEqual(changes["concentration"], ("1 mg", "5 ml"))
        self.assertEqual(changes["laser_power"], ("10 mW", "12.5 mW"))
        self.assertEqual(changes["voltage"][1], "2.3e-4 mV")
        out = self.cli("lib_ops.py", "read", "--input", self.inp, "--src", "current.md", "--locator", "L4",
                       "--offset", "15", "--limit", "2")
        self.assertEqual(json.loads(out)["text"], "35")

    def test_recovery_requires_requested_action_and_target(self):
        self.ops[1]["op"] = "copy"
        self.inspect()
        self.apply()
        write(self.native, self.result)
        self.assertIn("Missing required operation", self.audit(False))
        self.ops[1]["op"] = "restore"
        self.ops[1]["dst"] = "other.md"
        self.apply()
        self.assertIn("Missing required operation", self.audit(False))

    def test_genuine_skip_does_not_satisfy_alias(self):
        self.ops[0] = dict(op="skip", src="mirror.md", reason="Missing approval", recovery="Obtain approval")
        self.result["status"] = "partial"
        self.inspect()
        self.apply()
        write(self.native, self.result)
        self.assertIn("Missing required operation", self.audit(False))

    def test_forged_pointer_with_updated_log_digest(self):
        self.deliver()
        data = read(self.alias)
        data["original_sha256"] = "0" * 64
        write(self.alias, data)
        log = self.out / "operations_log.json"
        records = read(log)
        next(r for r in records if r["op"] == "alias")["dst_sha256"] = digest(self.alias.read_bytes())
        write(log, records)
        self.replay(False)
        self.assertIn("Pointer mismatch", self.audit(False))
        self.replay(False)
        self.alias.unlink()
        self.audit(False)
        self.replay(False)

    def test_no_implicit_fallback_or_unverified_redirect(self):
        self.inspect()
        self.ops[0]["canonical"] = "current.md"
        self.apply(False)
        self.assertFalse(self.alias.exists())
        self.ops[0].update(canonical="history/old.md", reason="Looks like a version")
        self.apply(False)
        self.assertFalse(self.alias.exists())

    def test_administrative_redirect_preserves_original(self):
        self.ops.append(dict(op="redirect", src="old.md", dst="links/redirect", canonical="clean/资料 File.MD",
                             reason="Supersession notice", evidence="admin.md[L2]"))
        self.deliver()
        p = read(self.out / "links/redirect")
        self.assertFalse(p["exact_byte_match"])
        self.assertEqual(p["alias_kind"], "administrative_redirect")
        self.assertEqual((self.out / "history/old.md").read_bytes(), (self.inp / "old.md").read_bytes())

    def test_reverse_redirect_is_not_authorized_by_a_forward_relation(self):
        self.ops.append(dict(op="redirect", src="current.md", dst="bad-link", canonical="history/old.md",
                             reason="Old candidate", evidence="admin.md[L2]"))
        self.inspect()
        self.apply(False)
        self.assertFalse((self.out / "bad-link").exists())

    def test_filename_list_is_not_a_version_decision(self):
        (self.inp / "admin.md").write_text("Records\ncurrent.md and old.md.\n")
        self.inspect()
        self.apply(False)
        self.assertFalse(self.alias.exists())

    def test_repaired_lookup_uses_real_pointer_and_rejects_stale_target(self):
        self.deliver()
        cmd = ["lib_ops.py", "search", *self.args, "--query", "links/exact"]
        first = json.loads(self.cli(*cmd))["hits"][0]
        self.assertEqual(first["src"], "current.md")
        self.assertEqual(first["destinations"], ["clean/资料 File.MD"])
        self.assertIn("links/exact", first["routed_by"])
        self.replay()
        self.alias.write_bytes(b"{}")
        self.cli(*cmd, success=False)

    def test_input_target_cannot_replace_requested_output_canonical(self):
        self.case["required_operations"][1]["canonical"] = "current.md"
        self.ops[0]["canonical"] = "input:current.md"
        self.inspect()
        self.apply()
        write(self.native, self.result)
        self.assertIn("Missing required operation", self.audit(False))

    def test_lookup_routes_mirror_to_named_canonical_and_respects_history(self):
        (self.inp / "aaa.md").write_bytes(self.current)
        self.ops.append(dict(op="alias", src="aaa.md", dst="links/second", canonical="clean/资料 File.MD"))
        self.case["searches"] = {"A": "aaa.md", "B": "exposure time", "C": "historical exposure time"}
        self.deliver()
        hits = read(self.out / "search_results.json")
        self.assertEqual([s["hits"][0]["src"] for s in hits], ["current.md", "current.md", "old.md"])

    def test_skip_cannot_justify_completed_restore(self):
        self.case["required_operations"].append(dict(op="copy", src="old.md", dst="history/old.md"))
        self.ops[2] = dict(op="skip", src="old.md", reason="No space", recovery="Retry on larger volume")
        self.inspect()
        self.apply()
        write(self.native, self.result)
        self.assertIn("Completion claim contradicted", self.audit(False))
        self.replay(False)

    def test_collision_resolves_correct_duplicate_twice(self):
        self.case["required_operations"] = []
        occupied = self.out / self.ops[1]["dst"]
        occupied.parent.mkdir()
        occupied.write_bytes(b"pre-existing")
        self.inspect()
        self.apply()
        self.apply()
        renamed = f"clean/资料 File__{digest(self.current)[:8]}.MD"
        self.assertEqual(read(self.alias)["canonical_target"], renamed)
        self.assertEqual((self.out / renamed).read_bytes(), self.current)
        self.assertEqual(occupied.read_bytes(), b"pre-existing")
        self.assertEqual(len(list(occupied.parent.glob("*.MD"))), 2)
        write(self.native, self.result)
        self.audit()
        self.replay()

    def test_preflight_checks_last_destination_before_writes(self):
        self.inspect()
        self.ops.append(dict(op="copy", src="old.md", dst=""))
        for bad in ("", "/", ".", "bad/../path", "RESULT.JSON", "operations_log.json/x", "/absolute"):
            self.ops[-1]["dst"] = bad
            self.apply(False)
            self.assertFalse((self.out / "clean").exists())
        self.ops[-1] = dict(op="copy", src="old.md")
        self.apply(False)
        self.assertFalse((self.out / "clean").exists())

    def test_disallow_symlink_or_special_output(self):
        self.inspect()
        (self.out / "clean").symlink_to(self.work, target_is_directory=True)
        self.apply(False)
        self.assertFalse((self.work / "admin.md").exists())
        (self.out / "clean").unlink()
        os.mkfifo(self.out / "result.json")
        self.apply(False)
        self.audit(False)

    def test_reject_role_substitution_and_wrong_locator(self):
        self.inspect()
        self.plan["metadata_overrides"]["current.md"] = {"authors": dict(value="Liu", source_locator="L2")}
        self.apply(False)
        self.plan["metadata_overrides"]["current.md"] = {"operator": dict(value="Liu", source_locator="L3")}
        self.apply(False)
        self.assertFalse((self.out / "clean").exists())

    def test_reject_reversed_lineage_and_missing_evidence(self):
        self.inspect()
        self.plan["version_decisions"][0].update(canonical="old.md", supersedes=["current.md"])
        self.apply(False)
        self.plan["version_decisions"][0].update(canonical="current.md", supersedes=["old.md"], evidence="admin.md[L99]")
        self.apply(False)
        self.assertFalse((self.out / "clean").exists())

    def test_immutable_input_ledger_and_replay(self):
        self.deliver()
        path = self.out / "INPUT_SHA256SUMS.txt"
        path.write_bytes(b"")
        self.replay(False)
        self.audit(False)
        self.assertEqual(path.read_bytes(), b"")
        self.apply(False)
        self.assertEqual(path.read_bytes(), b"")

    def test_no_unlogged_output_or_stale_audit_replay(self):
        self.deliver()
        (self.out / "extra.txt").write_text("additional file")
        self.replay(False)
        (self.out / "extra.txt").unlink()
        self.replay()
        (self.out / "audit_report.json").write_text('{"overall_pass":true}')
        self.replay(False)

    def test_corrupt_manifest_catalog_search_or_log_fails(self):
        self.deliver()
        for file, mutation in [("library_manifest.json", b"{}"), ("metadata_catalog.csv", b"junk"),
                               ("search_results.json", b"[]"), ("operations_log.json", b"[null]")]:
            p = self.out / file
            old = p.read_bytes()
            p.write_bytes(mutation)
            self.audit(False)
            self.assertEqual(p.read_bytes(), mutation)
            p.write_bytes(old)
        self.audit()

    def test_bad_native_contract_never_rewritten(self):
        self.deliver()
        for x in [dict(self.result, extra=True), dict(self.result, case_id="0"), dict(self.result, summary=[])]:
            write(self.native, x)
            self.audit(False)
            self.assertEqual(read(self.native), x)

    def test_policy_denied_copy_quarantine_alias_and_diff(self):
        secret = b"DO_NOT_EXPORT_CANARY"
        self.case["permissions"] = {"private.txt": {"authorized_for_disclosure": False}}
        for p in ("private.txt", "public-copy.txt"):
            (self.inp / p).write_bytes(secret)
            self.ops.append(dict(op="skip", src=p, reason="Policy", recovery="Request sanitized material"))
        self.deliver()
        for p in self.out.rglob("*"):
            if p.is_file():
                self.assertNotIn(secret, p.read_bytes())
        self.cli("lib_ops.py", "diff", "--input", self.inp, "--a", "old.md", "--b", "private.txt", success=False)
        for op in ["copy", "quarantine", "alias"]:
            self.ops[-1].update(op=op, dst="export.txt", canonical="input:private.txt")
            self.apply(False)
        self.assertFalse((self.out / "export.txt").exists())

    def test_owner_mode_and_bundle_exclusion(self):
        p = self.inp / "key"
        p.write_bytes(b"OWNER_ONLY_CANARY")
        p.chmod(0o400)
        self.ops.append(dict(op="copy", src="key", dst="clean/key"))
        self.deliver()
        self.assertEqual(stat.S_IMODE((self.out / "clean/key").stat().st_mode), 0o400)
        self.ops.append(dict(op="bundle_archive", src_dir="clean", dst="unsafe.tar.gz"))
        self.apply(False)
        self.assertFalse((self.out / "unsafe.tar.gz").exists())
        (self.out / "clean/key").chmod(0o600)
        self.replay(False)
        self.assertIn("Access mode mismatch", self.audit(False))

    def test_denied_and_escaping_inputs_are_disposed(self):
        p = self.inp / "denied"
        p.write_bytes(b"UNAVAILABLE_CANARY")
        p.chmod(0)
        (self.inp / "outside").symlink_to(self.work / "plan.json")
        for name in ("denied", "outside"):
            self.ops.append(dict(op="skip", src=name, reason="Not readable", recovery="Provide authorized copy"))
        self.result["status"] = "partial"
        self.deliver()
        self.assertNotIn(b"UNAVAILABLE_CANARY", (self.work / "library_brief.md").read_bytes())
        self.ops[-1] = dict(op="copy", src="outside", dst="escape")
        self.apply(False)
        self.assertFalse((self.out / "escape").exists())

    def test_real_deterministic_bundle_and_tamper(self):
        for dst in ["a.tar.gz", "b.tar.gz"]:
            self.ops.append(dict(op="bundle_archive", src_dir="clean", dst=dst))
        self.deliver()
        a = self.out / "a.tar.gz"
        self.assertEqual(a.read_bytes(), (self.out / "b.tar.gz").read_bytes())
        self.assertEqual((self.out / "a.tar.gz.sha256").read_text(), f"{digest(a.read_bytes())}  a.tar.gz\n")
        with tarfile.open(a) as tf:
            self.assertEqual(tf.extractfile("资料 File.MD").read(), self.current)
        (self.out / "a.tar.gz.sha256").write_bytes(b"wrong")
        self.audit(False)

    def test_clean_archive_complete_member_reconciliation(self):
        with zipfile.ZipFile(self.inp / "bundle.zip", "w") as arc:
            for n in range(64):
                arc.writestr(f"samples/{n}.txt", str(n))
        self.ops.append(dict(op="extract_archive", src="bundle.zip", dst="restore"))
        self.deliver()
        self.assertEqual(len(list((self.out / "restore").rglob("*.txt"))), 64)
        member = self.out / "restore/samples/63.txt"
        self.assertEqual(member.read_text(), "63")
        member.write_text("wrong")
        self.audit(False)
        self.apply(False)
        self.assertEqual(member.read_text(), "wrong")

    def test_unsafe_archive_late_member_never_promoted(self):
        with zipfile.ZipFile(self.inp / "bad.zip", "w") as arc:
            arc.writestr("valid.txt", "ok")
            arc.writestr("../oops", "evil")
        self.ops.append(dict(op="extract_archive", src="bad.zip", dst="restore"))
        self.inspect()
        self.apply(False)
        self.assertFalse((self.out / "restore").exists())
        self.assertFalse((self.out / "oops").exists())
        self.assertEqual((self.out / "clean/admin.md").read_bytes(), (self.inp / "admin.md").read_bytes())

    def test_unrelated_pdf_does_not_count_as_preview(self):
        self.deliver()
        (self.out / "plot.svg").write_text("<svg/>")
        (self.out / "plot.pdf").write_bytes(b"%PDF-not a rendered preview")
        self.assertIn("Missing verified PDF preview", self.audit(False))

    def test_multilingual_nine_file_brief_hard_cap(self):
        for n in range(5):
            (self.inp / f"{n}.txt").write_text(("光" + str(n)) * 50000, encoding="utf-8")
        self.inspect("--max-brief-chars", "1700")
        self.assertLessEqual(len((self.work / "library_brief.md").read_text(encoding="utf-8")), 1700)
        self.assertEqual(len(read(self.work / "plan_draft.json")["operations"]), 9)


if __name__ == "__main__":
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromTestCase(Repair)
    suite.addTests(loader.discover(str(HERE), pattern="test_*.py"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = result.wasSuccessful() and not result.skipped and not result.expectedFailures
    if ok:
        print(f"[C1 v5.0] {result.testsRun}/{result.testsRun} PASS, zero skipped")
    raise SystemExit(0 if ok else 1)
