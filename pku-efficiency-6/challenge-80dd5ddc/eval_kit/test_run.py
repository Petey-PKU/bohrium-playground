"""End-to-end acceptance tests. No imports from the authoring package."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


RUN=Path(__file__).resolve().parent.parent/"scripts"/"run.py"


class Acceptance(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.inp,self.work,self.out=[self.root/x for x in ("i","w","o")]
        self.inp.mkdir()
        self.files({"admin.md":"today.md supersedes former.md as canonical.",
                    "former.md":"Version: v1\nlimit: 3 ms\ngain: 1 dB",
                    "today.md":"Version: v2\nlimit: 7 ms\ngain: 4 dB",
                    "case.json":json.dumps({"case_id":0,"questions":{"Q1":"Compare limit and gain in former.md and today.md"}})})
        self.patch={"answers":{"Q1":{"claims":[["Current limit 7 ms, gain 4 dB","D03:L2","D03:L3"],
                                                ["Old limit 3 ms, gain 1 dB","D02:L2","D02:L3"]]}}}

    def files(self,items):
        for name,content in items.items():
            p=self.inp/name
            p.write_text(content,encoding="utf8")
            p.chmod(0o644)

    def read(self,name="result.json"):
        return json.loads((self.out/name).read_bytes())

    def invoke(self,patch=None):
        cmd=[sys.executable,"-B","-S",str(RUN),"--input",str(self.inp),"--output",str(self.out),"--work",str(self.work)]
        if patch is not None:
            cmd.extend(["--patch",json.dumps(patch)])
        child=subprocess.run(cmd,capture_output=True,text=True,timeout=35)
        self.assertEqual(child.returncode,0,child.stdout+child.stderr)
        return child.stdout

    def test_history_and_portable_search(self):
        s=self.invoke()
        for value in ("3 ms","7 ms","1 dB","4 dB","D01:L1"):
            self.assertIn(value,s)
        self.assertEqual(self.read()["status"],"partial")
        self.assertIn("replay True pending []",self.invoke(self.patch))
        self.assertEqual(self.read()["status"],"completed")
        self.assertEqual(self.read("operations-log.json"),self.read("operations_log.json"))
        for n in ("search_kb.py","kb_index.json"):
            shutil.copy(self.out/n,self.root/n)
        data=json.loads(subprocess.check_output([sys.executable,"-I","-B","-S",str(self.root/"search_kb.py"),"search",
                                                "--query","limit","--version","historical"],cwd=self.root))
        self.assertEqual([h["text"] for h in data["hits"]],["limit: 3 ms"])

    def test_native_string_sidecar(self):
        contract=dict(type="object",required=["case_id","payload"],properties={
            "case_id":{"type":"integer"},"payload":{"type":"object","additionalProperties":False,
            "properties":{"responses":{"type":"object","additionalProperties":{"type":"string"}}}}},additionalProperties=False)
        self.files({"case.json":json.dumps({"case_id":0,"output_contract":contract}),
                    "task.md":"## 问题\n1. 比较 today.md 和 former.md 的 limit 数值？"})
        self.invoke()
        self.assertIn("replay True pending []",self.invoke(self.patch))
        self.assertEqual(set(self.read()),{"case_id","payload"})
        self.assertIsInstance(self.read()["payload"]["responses"]["Q1"],str)
        self.assertEqual(self.read("evidence_map.json")[0]["pointer"],"/payload/responses/Q1")

    def test_conflict_visible_in_string_and_bad_patch_keeps_replay(self):
        self.files({"case.json":json.dumps(dict(case_id="qa",questions={"Q1":"Compare observations"},
            output_contract=dict(type="object",additionalProperties=False,
                properties=dict(case_id={},responses=dict(type="object",additionalProperties=dict(type="string")))))),
            "admin.md":"No agreed decision."})
        self.patch["answers"]["Q1"]["status"]="conflict"
        self.assertIn("replay True",self.invoke(self.patch))
        self.assertIn("冲突",self.read()["responses"]["Q1"])
        original={p.relative_to(self.out):p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        self.assertIn("retained",self.invoke({"fields":{"not_allowed":1}}))
        self.assertEqual(original,{p.relative_to(self.out):p.read_bytes() for p in self.out.rglob("*") if p.is_file()})

    def test_reject_swapped_quantity_and_preserve_answer(self):
        self.invoke(self.patch)
        body=self.read()["answers"]
        for item in (["Current limit 3 ms","D02:L2","D03:L2"],["Wrong ID","D99:L1"],
                     ["Current limit 70 ms","D03:L2"],["Current limit 7 nm","D03:L2"]):
            s=self.invoke({"answers":{"Q1":item}})
            self.assertIn("Check",s)
            self.assertEqual(self.read()["answers"],body)
        self.assertIn("replay True",self.invoke())

    def test_prose_deny_alias_restore(self):
        self.files({"task.md":"禁止披露 `z.txt`。\n复制 `today.md` 到 `restored/copy.md`，不得更改原件。\n"
                               "为 `twin.md` 创建别名 `fix/twin.alias.json` 指向 `today.md`。",
                    "z.txt":"MARKER_WITHHELD","twin.md":(self.inp/"today.md").read_text()})
        s=self.invoke(self.patch)
        self.assertIn("replay True",s)
        self.assertEqual(self.read("fix/twin.alias.json")["canonical_target"],"today.md")
        self.assertEqual((self.out/"restored/copy.md").read_bytes(),(self.inp/"today.md").read_bytes())
        for d in (self.out,self.work):
            for f in d.rglob("*"):
                if f.is_file():
                    self.assertNotIn(b"MARKER_WITHHELD",f.read_bytes())

    def test_blocked_and_absent(self):
        self.files({"case.json":json.dumps(dict(case_id="qa",questions={"Q1":"Value in x.txt?","Q2":"Price?"})),
                    "x.txt":"Unreachable text"})
        (self.inp/"x.txt").chmod(0)
        self.addCleanup((self.inp/"x.txt").chmod,0o600)
        self.assertIn("BLOCKED",self.invoke())
        self.assertIn("replay True pending []",self.invoke({"answers":{"Q1":{"status":"blocked"},
                                                                          "Q2":{"status":"absent","missing":"price"}}}))
        r=self.read()
        self.assertEqual(r["status"],"partial")
        self.assertEqual(r["answers"][0]["blocked_files"],["x.txt"])
        self.assertNotIn("x.txt",r["answers"][1]["searched_scope"])

    def test_no_overwrite_and_gate_locality(self):
        self.invoke()
        native=(self.out/"result.json")
        native.write_text('{"case_id":0,"manual":"kept"}')
        self.invoke(self.patch)
        self.assertEqual(self.read()["manual"],"kept")
        self.assertTrue((self.work/"proposed/result.json").is_file())

    def test_copy_deny_does_not_block_authorized_sibling(self):
        self.files({"case.json":json.dumps(dict(case_id="copy",no_copy=["today.md"],operations=[
            {"op":"restore","src":"today.md","dst":"denied.txt"},{"op":"restore","src":"former.md","dst":"allowed.md"}]))})
        self.invoke()
        self.assertTrue((self.out/"allowed.md").is_file())
        self.assertFalse((self.out/"denied.txt").exists())
        self.assertEqual(self.read()["status"],"partial")
