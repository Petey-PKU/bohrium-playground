"""Black-box v6 workflow tests, independent of production imports."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


class Runner(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.src, self.work, self.out = (self.home/n for n in ("材料", "private", "公开"))
        self.src.mkdir()
        self.entry = Path(__file__).resolve().parents[1]/"scripts"/"run.py"
        self.case = {"case_id":42}
        self.task = "将 `新版.md` 恢复至 `当前/协议 甲.md`，不得覆盖。\n将 `旧版.md` 归档至 `历史/`。"
        (self.src/"新版.md").write_text("# 协议\n增益：6 dB\n操作员：林安\n")
        (self.src/"旧版.md").write_text("# 协议\n增益：4 dB\n")
        (self.src/"公告.md").write_text("新版.md 取代 旧版.md。\n")

    def invoke(self, patch=None, ok=True):
        if not (self.src/"case.json").exists():
            (self.src/"case.json").write_text(json.dumps(self.case,ensure_ascii=False))
            (self.src/"task.md").write_text(self.task)
        cmd = [sys.executable,"-B","-S",self.entry,"--input",self.src,"--work",self.work,"--output",self.out]
        if patch is not None:
            cmd += ["--patch",json.dumps(patch,ensure_ascii=False)]
        result = subprocess.run(cmd,cwd=self.home,capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode==0, ok, result.stdout+"\n"+result.stderr)
        self.assertNotIn("Traceback",result.stderr)
        return read(self.out/"result.json")

    def test_explicit_no_limitations_marker(self):
        self.case.update(output_contract={"case_id":"integer","status":"string","uncertainty":"string"})
        self.task+="\nuncertainty 请写存在的限制，没有时填写「无」。"
        self.assertEqual(self.invoke()["uncertainty"],"无")
        self.assertEqual(self.invoke({"native":{"uncertainty":"仅核对已提供附件"}})["uncertainty"],"仅核对已提供附件")

    def test_chinese_paths_and_idempotent_replay(self):
        got = self.invoke()
        self.assertEqual(got["status"],"completed")
        self.assertEqual(got["case_id"],42)
        self.assertEqual((self.out/"当前/协议 甲.md").read_bytes(),(self.src/"新版.md").read_bytes())
        self.assertTrue((self.out/"历史/旧版.md").exists())
        self.assertIn("6 dB",(self.out/"handover_report.md").read_text())
        ledger = (self.out/"operations_log.json").read_bytes()
        self.invoke()
        self.assertEqual((self.out/"operations_log.json").read_bytes(),ledger)
        self.assertEqual((self.out/"operations-log.json").read_bytes(),ledger)

    def test_bad_metadata_and_lineage_leave_copies(self):
        got = self.invoke({"metadata_overrides":{"新版.md":{"operator":{"value":"林安","source_locator":"L2"}}},
                           "version_decisions":[{"canonical":"旧版.md","supersedes":["新版.md"],"evidence":"公告.md[L1]"}]})
        self.assertEqual(got["status"],"partial")
        self.assertTrue((self.out/"当前/协议 甲.md").is_file())
        self.assertTrue(read(self.out/"audit_report.json")["overall_pass"])
        self.assertFalse(read(self.out/"audit_report.json")["task_complete"])
        fixed = self.invoke({"metadata_overrides":{"新版.md":{"operator":{"value":"林安","source_locator":"L3"}}}})
        self.assertEqual(fixed["status"],"completed")

    def test_target_denial_and_traversal(self):
        self.task += "\n禁止复制 `旧版.md` 到 `违规.md`。"
        got = self.invoke({"operations":[{"op":"copy","src":"旧版.md","dst":"违规.md"},
                                         {"op":"copy","src":"公告.md","dst":"../bad.md"}]})
        self.assertEqual(got["status"],"partial")
        self.assertTrue((self.out/"当前/协议 甲.md").is_file())
        self.assertFalse((self.home/"bad.md").exists())
        self.assertFalse((self.out/"违规.md").exists())

    def test_private_bytes_and_mirror(self):
        canary = "RESTRICTED_4BE29F7"
        for n in ("个人.txt","镜像.txt"):
            (self.src/n).write_text(canary)
        self.task += "\n禁止披露 `个人.txt` 的正文。"
        self.invoke()
        for p in self.out.rglob("*"):
            if p.is_file():
                self.assertNotIn(canary.encode(),p.read_bytes())

    def test_closed_contract_and_manual_edit(self):
        self.case["output_contract"]={"type":"object","properties":{"case_id":{"type":"integer"},
              "summary":{"type":"string"},"status":{"enum":["done","partial"]}},
              "required":["case_id","status","summary"],"additionalProperties":False}
        a = self.invoke()
        self.assertEqual(set(a), {"case_id","summary","status"})
        self.assertEqual(a["status"],"done")
        self.invoke({"native":{"summary":"经办人复核完毕"}})
        self.assertEqual(self.invoke()["summary"],"经办人复核完毕")
        a["summary"]="Edited locally"
        (self.out/"result.json").write_text(json.dumps(a))
        self.assertEqual(self.invoke(),a)
        self.assertTrue((self.work/"proposed/result.json").is_file())

    def test_portable_index_and_patch(self):
        self.case["questions"]={"Q1":"当前增益是多少？"}
        result = self.invoke()
        self.assertIn("6 dB",result["answers"][0]["answer"])
        cmd = [sys.executable,"-B","-S",self.out/"search_library.py","--query","旧版.md 当前增益"]
        reply = subprocess.run(cmd,capture_output=True,text=True,check=True,cwd=self.home)
        hit = json.loads(reply.stdout)[0]
        self.assertEqual(hit["src"],"新版.md")
        self.assertEqual(hit["sha256"],hashlib.sha256((self.src/"新版.md").read_bytes()).hexdigest())
        got = self.invoke({"answers":{"Q1":{"answer":"当前为 6 dB","evidence":["新版.md[L2]"]}}})
        self.assertEqual(got["answers"][0]["answer"],"当前为 6 dB")
        (self.out/hit["dst"]).write_text("tampered")
        self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)

    def test_mirror_and_recovery_to_two_places(self):
        (self.src/"影印.md").write_bytes((self.src/"新版.md").read_bytes())
        self.case["operations"]=[dict(op="restore",src="新版.md",dst="active.md"),
                                 dict(op="copy",src="新版.md",dst="backup.md"),
                                 dict(op="alias",src="影印.md",canonical="active.md",dst="pointer.json")]
        got = self.invoke()
        self.assertEqual(got["status"],"completed")
        self.assertEqual(read(self.out/"pointer.json")["canonical_target"],"active.md")
        self.assertEqual((self.out/"active.md").read_bytes(),(self.out/"backup.md").read_bytes())

    def test_positive_and_negative_same_line(self):
        self.task = "将 `新版.md` 和 `旧版.md` 复制到 `归档/同名.md`，严禁覆盖！"
        self.invoke()
        self.assertEqual((self.out/"归档/同名.md").read_bytes(),(self.src/"新版.md").read_bytes())
        self.assertEqual(len(list((self.out/"归档").glob("*.md"))),2)

    def test_table_cross_row_coordinate_disambiguates_shared_sample(self):
        self.case["searches"]={"S8":"南湖记录中 M-7 的相位延迟是多少 ms？"}
        for site,value in (("东山",44),("南湖",14)):
            folder=self.src/site
            folder.mkdir()
            (folder/"信号.csv").write_text(f'编号,相位延迟(ms),说明\nM-72,49,ref\nM-7,{value},"a\nb"\n')
        result = self.invoke()
        row = result["searches"][0]
        self.assertIn("14 ms",row["answer"])
        self.assertIn("南湖/信号.csv[L3-L4]",row["answer"])
        self.assertNotIn("44 ms",row["answer"])
        self.assertEqual(row["citations"][0]["table"]["header_locator"],"L1")
        hit = subprocess.run([sys.executable,"-B","-S",self.out/"search_library.py","--query",
                              self.case["searches"]["S8"]],capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(hit.stdout)[0]["evidence"]["locator"],"L3-L4")
        unknown = subprocess.run([sys.executable,"-B","-S",self.out/"search_library.py","--query",
                                  "南湖 M-55 相位延迟"],capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(unknown.stdout),[])

    def test_same_names_preserve_workorder_order_and_text_scope(self):
        self.task = "归档 `Z组/实验.txt` 和 `B组/实验.txt` 至 `归档/day.txt`，同名时保留第一份并为后者改名。"
        self.case["questions"]={"Q4":"Z组的误差上限是多少？"}
        for group,value in (("B组",4),("Z组",9)):
            (self.src/group).mkdir()
            (self.src/group/"实验.txt").write_text(f"组别：{group}\n误差上限：{value} mV")
        got = self.invoke()
        self.assertEqual((self.out/"归档/day.txt").read_bytes(),(self.src/"Z组/实验.txt").read_bytes())
        self.assertEqual(len(list((self.out/"归档").glob("day__*.txt"))),1)
        self.assertIn("9 mV",got["answers"][0]["answer"])
        self.assertNotIn("4 mV",got["answers"][0]["answer"])

    def test_pending_parallel_records_preserve_both_without_inventing_priority(self):
        self.task="归档两份并行有效的文档，记录分歧。"
        self.case["output_contract"]={"type":"object","required":["case_id","status","handover"],
            "properties":{"case_id":{"type":"integer"},"status":{"type":"string"},
            "handover":{"type":"object","properties":{"disputes":{"type":"array"}},
                        "required":["disputes"],"additionalProperties":False}},"additionalProperties":False}
        for group,value in (("west",108),("south",119)):
            (self.src/group).mkdir()
            (self.src/group/"pump.md").write_text(f"# Pressure\nStatus: Active\n负载阈值：{value} kPa\n")
        got = self.invoke()
        self.assertEqual(got["status"],"partial")
        conflict = got["handover"]["disputes"][0]
        self.assertEqual(conflict["status"],"unresolved")
        self.assertIsNone(conflict["canonical"])
        self.assertEqual({e["value"] for e in conflict["evidence"]},{"108 kPa","119 kPa"})
        self.assertEqual({e["locator"] for e in conflict["evidence"]},{"L3"})
        self.assertIn("冲突待决",(self.out/"handover_report.md").read_text())

    def test_reviewed_template_with_custom_columns_reuse_and_history(self):
        self.case.update(searches={"Y":"归档主件"},output_contract={
            "case_id":"integer","status":"string","records":"array","searches":"object","recovery":"string"})
        self.task="分类路径为 vault/<组别>/<类别>/<文件名>，同名都加修订后缀。"
        for name in ("V1","V2"):
            (self.src/name).mkdir()
            (self.src/name/"run.txt").write_text(name)
        (self.src/"shared-copy.txt").write_text("V2")
        first = self.invoke()
        self.assertFalse((self.out/"library").exists())
        self.assertEqual(first["status"],"partial")
        docs=read(self.work/"library_audit.json")["documents"]
        ids={d["rel_path"]:d["doc_id"] for d in docs}
        one,two,mirror=ids["V1/run.txt"],ids["V2/run.txt"],ids["shared-copy.txt"]
        mapping={k:["G7","A","report",None] for k in ids.values()}
        mapping[one]=["G2","Zero","log",1]
        mapping[two]=["G2","Zero","log",2,one]
        mapping[mirror]={"canonical":two}
        got=self.invoke(dict(layout="vault/{team}/{genre}/{filename}",suffix="_v{revision}",
                             columns=["team","name","genre","revision","previous"],
                             rows=mapping,searches={"Y":[two,mirror]}))
        self.assertEqual(set(got),set(self.case["output_contract"]))
        self.assertEqual(got["status"],"completed")
        rec={r["src"]:r for r in got["records"]}
        self.assertEqual(rec["V2/run.txt"]["previous"],"V1/run.txt")
        self.assertEqual(rec["V1/run.txt"]["dest"],"vault/G2/log/run_v1.txt")
        self.assertEqual(rec["shared-copy.txt"]["dest"],"vault/G2/log/run_v2.txt")
        self.assertEqual(rec["shared-copy.txt"]["canonical"],"V2/run.txt")
        self.assertEqual(got["searches"]["Y"],["V2/run.txt"])
        self.assertEqual(len(list((self.out/"vault/G2/log").glob("*"))),2)
        self.assertEqual(self.invoke(),got)
        self.assertIn("V2/run.txt",read(self.out/"library_index.json")["by_value"]["Zero"])
        self.assertTrue((self.out/"vault/G2/log/run_v2.txt").read_text()=="V2")

    def test_short_ids_cannot_override_denied_hash_or_path(self):
        self.task="路径 shelf/{folder}/{filename}，拒读记录要保留。"
        self.case.update(denied_paths=["旧版.md"], expected_sha256={"新版.md":"a"*64},
                         output_contract={"case_id":"integer","records":"array","status":"string"})
        got=self.invoke(dict(layout="shelf/{folder}/{filename}",columns=["folder"],
                             rows={"旧版.md":["held"],"新版.md":["held"],"公告.md":[".."]}))
        rows={r["src"]:r for r in got["records"]}
        self.assertEqual(set(rows["旧版.md"]),{"src","action","note"})
        self.assertEqual(rows["旧版.md"]["action"],"denied")
        self.assertEqual(rows["新版.md"]["action"],"mismatch")
        self.assertEqual(rows["新版.md"]["sha256"],hashlib.sha256((self.src/"新版.md").read_bytes()).hexdigest())
        self.assertFalse((self.out/"shelf").exists())
        self.assertFalse((self.home/"公告.md").exists())

    def test_fixed_columns_search_objects_and_verified_duplicate(self):
        def spec(fields):
            return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}
        def array(keys):
            return {"type":"array","items":spec({k:{"type":v} for k,v in keys.items()})}
        self.task="按指定路径整理，镜像共用主件。检索给出来源和数值。"
        (self.src/"mirror.txt").write_bytes((self.src/"新版.md").read_bytes())
        self.case.update(operations=[dict(op="restore",src="新版.md",dst="a.txt"),
                                     dict(op="copy",src="旧版.md",dst="b.txt"),
                                     dict(op="copy",src="公告.md",dst="c.txt")],
                         searches={"Q9":"有效增益是多少？"},
                         output_contract=spec(dict(case_id={"type":"integer"},status={"type":"string"},
                             inventory=array(dict.fromkeys(("src","dst","sha256","action","topic","parent_src"),"string")),
                             searches=array({"id":"string","src":"string","gain":"integer"}),
                             observation={"type":"string"},recovery={"type":"string"})))
        first=self.invoke(ok=False)
        self.assertEqual(first["status"],"partial")
        ids={d["rel_path"]:d["doc_id"] for d in read(self.work/"library_audit.json")["documents"]}
        a,b,m=ids["新版.md"],ids["旧版.md"],ids["mirror.txt"]
        rows={a:["active",b],b:["obsolete",""],m:["mirror",a],ids["公告.md"]:["notice",""]}
        result=self.invoke(dict(columns=["topic","parent_src"],rows=rows,
                           searches=[dict(id="Q9",src=a,gain=6)],native={"observation":"公告裁决"}))
        self.assertEqual(result["status"],"completed")
        self.assertEqual(result["searches"],[{"id":"Q9","src":"新版.md","gain":6}])
        inv={x["src"]:x for x in result["inventory"]}
        self.assertEqual(inv["新版.md"]["action"],"restore")
        self.assertEqual(inv["新版.md"]["parent_src"],"旧版.md")
        self.assertEqual(inv["mirror.txt"]["action"],"duplicate")
        self.assertEqual(inv["mirror.txt"]["dst"],"a.txt")
        self.assertEqual(inv["mirror.txt"]["sha256"],hashlib.sha256((self.src/"mirror.txt").read_bytes()).hexdigest())
        self.assertFalse((self.out/"library").exists())
        self.assertEqual(read(self.out/"search_results.json")[0]["response"],result["searches"][0])
        self.assertIn('"gain": 6',(self.out/"handover_report.md").read_text())
        self.assertIn("a.txt",result["recovery"])
        self.assertEqual(self.invoke(),result)
        bad=self.invoke({"rows":{a:{"dst":"unsafe.txt","topic":"bad","parent_src":"invalid"}}},ok=False)
        self.assertEqual(bad["status"],"partial")
        self.assertNotEqual(next(x for x in bad["inventory"] if x["src"]=="新版.md")["dst"],"unsafe.txt")
        self.assertFalse((self.out/"unsafe.txt").exists())

    def test_reviewed_search_rejects_unknown_and_denied_ids(self):
        self.case.update(denied_paths=["旧版.md"], searches={"X":"查询信号"})
        response=self.invoke({"native":{"searches":[{"id":"X","src":"旧版.md"},{"id":"extra","src":"新版.md"}]}})
        self.assertEqual(response["status"],"partial")
        self.assertEqual(response["searches"],[])
        self.assertEqual(read(self.out/"search_results.json")[0]["sources"],[])
