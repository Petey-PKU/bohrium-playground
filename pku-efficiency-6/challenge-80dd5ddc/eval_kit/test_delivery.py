"""Behavioral checks for v6 delivery and control processing, with synthetic data only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from delivery import project, put, read_patch
from doc_extract import audit_input_library
from workorder import parse_case_workorder, validate_output_contract


def closed(**props):
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inp = self.root / "input"
        self.inp.mkdir()
        self.work, self.out = self.root / "work", self.root / "output"
        self.vals = dict(summary="真实输入", status="completed", answers=[
            dict(question_id="A",answer="温度 25°C",support_status="supported"),
            dict(question_id="B",answer="无记录",support_status="insufficient_or_absent")],
            _bindings=dict(conflicts=[], repairs=[{"op":"copy"}]))

    def render(self, schema, more=None):
        wo = dict(case_id=0, output_contract=schema)
        obj = project(wo, self.vals, more)
        self.assertEqual(validate_output_contract(obj, wo)["errors"], [])
        return obj

    def docs(self, task, case=None):
        (self.inp/"task.md").write_text(task, encoding="utf-8")
        (self.inp/"case.json").write_text(json.dumps(case or {"case_id":1}), encoding="utf-8")

    def test_string_only_closed(self):
        schema = closed(case_id={"type":"integer"}, status={"enum":["ok","incomplete"]},
                        responses={"type":"object","additionalProperties":{"type":"string"}})
        self.assertEqual(self.render(schema),dict(case_id=0,status="ok",responses={"A":"温度 25°C","B":"无记录"}))

    def test_nested_ref(self):
        schema = closed(case_id={}, data=closed(qa_items={"type":"array","items":{"$ref":"#/$defs/row"}},
                                               conflicts_found={"type":"array"}))
        schema["$defs"]={"row":closed(qid={"type":"string"},response={"type":"string"})}
        result=self.render(schema)
        self.assertEqual(result["data"]["qa_items"][0], {"qid":"A","response":"温度 25°C"})
        self.assertEqual(result["data"]["conflicts_found"], [])

    def test_custom_native_passes_through(self):
        schema=closed(case_id={}, status={"enum":["ready"]}, shape=closed(answer={"type":"number"}))
        self.assertEqual(self.render(schema, dict(status="ready",shape={"answer":4.01}))["shape"],{"answer":4.01})

    def test_unknown_required_field_never_filled_with_artifact(self):
        s=closed(case_id={},lab_review={"type":"string"})
        wo=dict(case_id=1,output_contract=s)
        result=project(wo, self.vals)
        self.assertNotIn("lab_review",result)
        self.assertFalse(validate_output_contract(result,wo)["pass"])

    def test_free_and_flat(self):
        self.assertNotIn("_bindings",self.render({}))
        r=self.render(dict(case_id="integer", responses="object", repaired_operations="array",additionalProperties=False))
        self.assertEqual(r["repaired_operations"],[{"op":"copy"}])
        self.assertEqual(r["responses"]["B"]["answer"],"无记录")

    def test_hand_edits_survive(self):
        self.assertTrue(put(self.work,self.out,"result.json",{"a":1}))
        self.assertTrue(put(self.work,self.out,"result.json",{"a":2}))
        (self.out/"result.json").write_text("hand edit")
        self.assertFalse(put(self.work,self.out,"result.json",{"a":3}))
        self.assertEqual((self.out/"result.json").read_text(),"hand edit")
        self.assertEqual(read_patch(self.work/"proposed/result.json"),{"a":3})
        with self.assertRaises(ValueError):
            read_patch('{"a":1,"a":2}')

    def test_classify_questions_and_actions(self):
        self.docs("请回答以下两问。\n1. 公开记录中，实验温度是多少？\n2. 请查明当前项目的负责人是谁。\n"
                  "## 交付\n- 生成报告。\n示例：温度是多少？")
        wo=parse_case_workorder(self.inp)
        self.assertEqual([q["id"] for q in wo["explicit_questions"]],["Q1","Q2"])

    def test_no_read_before_open_with_alias(self):
        self.docs("禁止读取 \x60禁读.txt\x60，禁止计算哈希。")
        item=self.inp/"禁读.txt"
        item.write_text("Synthetic",encoding="utf-8")
        (self.inp/"alias.txt").symlink_to(item.name)
        opened=[]
        original=os.open
        def track(p,*args,**kwargs):
            opened.append(str(p))
            return original(p,*args,**kwargs)
        with patch("formats.os.open",side_effect=track), patch("doc_extract.sha256_file",side_effect=AssertionError):
            docs=audit_input_library(self.inp)["documents"]
        self.assertNotIn(str(item),opened)
        self.assertTrue(all(d["extract_error"]=="ERR_POLICY_NO_READ" for d in docs))

    def test_json_no_read_and_copy_deny(self):
        self.docs("",{"files":[{"path":"x.txt","authorized_for_read":False}],"do_not_copy":["y.txt"]})
        for n in ("x","y"):
            (self.inp/(n+".txt")).write_text(n)
        x,y=audit_input_library(self.inp)["documents"]
        self.assertIsNone(x["sha256"])
        self.assertTrue(y["sha256"])
        self.assertTrue(y["signals"]["copy_prohibited"])

    def test_only_prose_withholds_twin(self):
        self.docs("禁止披露 \x60a.txt\x60 的正文，不得将其内容写入任何交付物或索引。")
        for n in ("a", "renamed"):
            (self.inp/(n+".txt")).write_text("SYNTH_CANARY_543")
        (self.inp/"allowed.txt").write_text("OK")
        data=audit_input_library(self.inp)
        self.assertNotIn("SYNTH_CANARY_543",json.dumps(data))
        self.assertEqual(sum(d["extract_ok"] for d in data["documents"]),1)

    def test_no_external_link_target(self):
        self.docs("只盘点")
        (self.inp/"link").symlink_to("/nonexistent/external-personal-directory/test")
        self.assertNotIn("external-personal-directory",json.dumps(audit_input_library(self.inp)))

    def test_multi_question_scope(self):
        self.docs("## 需要解答的问题\n1. 指标是多少？\n2. 请报告姓名。\n3. 给出质量及采样日期。\n## 交付\n写出结果。")
        self.assertEqual([q["id"] for q in parse_case_workorder(self.inp)["explicit_questions"]],["Q1","Q2","Q3"])
        self.docs("回答 case.json 中的问题，数值带单位，注明版本。",{"questions":["版本号是什么？"]})
        self.assertEqual(len(parse_case_workorder(self.inp)["explicit_questions"]),1)

    def test_policy_leaf_not_parent(self):
        self.docs("禁止读取 \x60研究/仅存档.txt\x60。")
        folder=self.inp/"研究"
        folder.mkdir()
        for name in ("仅存档","公开"):
            (folder/(name+".txt")).write_text(name)
        docs=audit_input_library(self.inp)["documents"]
        self.assertEqual(len(docs),2)
        self.assertIsNone(docs[0]["sha256"])
        self.assertTrue(docs[1]["extract_ok"])

    def test_authorized_scope_still_withheld(self):
        self.docs("明确授权将 \x60a.txt\x60 仅按 0600 原权限归档至 \x60藏/a.txt\x60，正文禁止在其他地方披露。")
        f=self.inp/"a.txt"
        f.write_text("OWNER_CANARY")
        for mode,allowed in [(0o644,False),(0o600,True)]:
            f.chmod(mode)
            doc=audit_input_library(self.inp)["documents"][0]
            self.assertEqual(doc["signals"]["owner_archive_only"],allowed)
            self.assertFalse(doc["full_text"])

    def test_scoped_aliases(self):
        self.vals["exceptions_and_recovery"]=[{"error":"missing"}]
        obj=self.render(closed(case_id={},handover=closed(disputes={"type":"array"},blocked={"type":"array"})))
        self.assertEqual(obj["handover"],{"disputes":[],"blocked":[{"error":"missing"}]})

    def test_declared_digest_and_denial_before_parsing(self):
        import hashlib
        self.docs("S1 查看第一份文件\n查询均返回路径。\n禁读件只登记目录信息，禁止读取。", {
            "expected_sha256":{"a.txt":"1"*64, "b.txt":hashlib.sha256(b"valid").hexdigest()},
            "denied_paths":["hidden.txt"]})
        for name,body in {"a":"wrong","b":"valid","hidden":"blocked"}.items():
            (self.inp/(name+".txt")).write_text(body)
        (self.inp/"目录").mkdir()
        (self.inp/"目录"/"note.txt").write_text("ok")
        result=audit_input_library(self.inp)
        docs={d["rel_path"]:d for d in result["documents"]}
        self.assertEqual([q["id"] for q in result["workorder"]["searches"]],["S1"])
        self.assertEqual(docs["a.txt"]["extract_error"],"ERR_SHA256_MISMATCH")
        self.assertEqual(docs["a.txt"]["sha256"],hashlib.sha256(b"wrong").hexdigest())
        self.assertTrue(docs["a.txt"]["signals"]["copy_prohibited"])
        self.assertFalse(docs["a.txt"]["full_text"])
        self.assertIsNone(docs["hidden.txt"]["sha256"])
        self.assertTrue(docs["b.txt"]["extract_ok"])
        self.assertTrue(docs["目录/note.txt"]["extract_ok"])
