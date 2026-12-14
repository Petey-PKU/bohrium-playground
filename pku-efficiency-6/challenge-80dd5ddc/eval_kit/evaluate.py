#!/usr/bin/env python3
"""Local CLI-level regression tests. Expected text, positions, hashes and outcomes are independently specified."""

from __future__ import annotations

import json
import hashlib
import os
import unittest
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"


def _make_minimal_pdf(pages: list[str]) -> bytes:
    objs = []
    page_ids, content_ids = [], []
    next_id = 3
    for _ in pages:
        page_ids.append(next_id)
        content_ids.append(next_id + 1)
        next_id += 2
    font_id = next_id
    objs.append((1, b"<< /Type /Catalog /Pages 2 0 R >>"))
    kids = " ".join(f"{pid} 0 R" for pid in page_ids).encode()
    objs.append((2, b"<< /Type /Pages /Kids [ " + kids + b" ] /Count " + str(len(pages)).encode() + b" >>"))
    for text, pid, cid in zip(pages, page_ids, content_ids):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        lines = safe.split("\n")
        stream_parts = ["BT /F1 12 Tf 72 720 Td"]
        for i, ln in enumerate(lines):
            if i > 0:
                stream_parts.append("0 -18 Td")
            stream_parts.append(f"({ln}) Tj")
        stream_parts.append("ET")
        stream = "\n".join(stream_parts).encode("latin-1")
        objs.append((pid, f"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> /MediaBox [0 0 612 792] /Contents {cid} 0 R >>".encode()))
        objs.append((cid, b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"))
    objs.append((font_id, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"))
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for oid, body in objs:
        offsets[oid] = len(out)
        out.extend(f"{oid} 0 obj\n".encode() + body + b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for oid in range(1, len(objs) + 1):
        out.extend(f"{offsets[oid]:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode())
    return bytes(out)


def _make_pptx(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Cover Slide</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')
        zf.writestr("ppt/slides/slide2.xml", '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Hold time is 72.5 hours</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>')


def fixture_office(inp):
    _make_pptx(inp / "slides.pptx")
    (inp / "report.pdf").write_bytes(_make_minimal_pdf(["Overview", "Measured gain 4.80 dB"]))
    with zipfile.ZipFile(inp / "data.xlsx", "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="rel"><sheets><sheet name="Lab, 1" r:id="r1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData>'
                   '<row><c r="A1" t="inlineStr"><is><t>Sample</t></is></c>'
                   '<c r="C1" t="inlineStr"><is><t>gain_db</t></is></c></row>'
                   '<row><c r="A17" t="inlineStr"><is><t>X9</t></is></c>'
                   '<c r="C17"><v>4.80</v></c></row></sheetData></worksheet>')
    with zipfile.ZipFile(inp / "table.docx", "w") as z:
        z.writestr("word/document.xml", '<document><body><p/><p><r><t>Report</t></r></p>'
                   '<tbl><tr><tc><p><r><t>test</t></r></p></tc><tc><p><r><t>2</t></r></p>'
                   '<p><r><t>27</t></r></p></tc></tr></tbl></body></document>')


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode()


def link(path="current.md", locator="L2", quote="exposure_time: 35 ms", **extra):
    return dict(file_path=path, locator=locator, verbatim_quote=quote, **extra)


def row(*citations):
    return dict(answer="Current exposure is 35 ms.", citations=list(citations), support_status="supported")


class CorpusCLI(unittest.TestCase):
    """Tests interact only with CLIs and observable file contents."""

    def command(self, *args, expect=0):
        result = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True,
                                timeout=60, env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"})
        self.assertEqual(result.returncode, expect, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inp, self.out, self.work = (self.root / n for n in ("input", "output", "work"))
        self.common = ("--input", self.inp, "--output", self.out, "--work", self.work)
        self.inp.mkdir()
        self.case = dict(case_id=0, questions={"Q1":"What is the current exposure time?"},
                         searches={"S1":"β 脉冲"}, output_contract=dict(
                             type="object", required=["case_id", "status", "responses"],
                             properties=dict(case_id={"type":"integer"}, status={"type":"string"},
                                             responses={"type":"object"}), additionalProperties=False))
        self.result = dict(case_id=0, status="completed", responses=dict(Q1=row(link())))
        inputs = {"current.md": "# Unit\nexposure_time: 35 ms\n10² W/m²   β 脉冲\n",
                  "old.md":"# Unit\nexposure_time: 42 ms\n",
                  "admin.md":"current.md supersedes old.md as canonical.\n",
                  "locked.txt":"BLINDED_TOKEN\n", "secret.md":"DISCLOSURE_PROHIBITED\nTOP_SECRET_ALPHA\n",
                  "private.txt":"PRIVATE_CANARY\n"}
        inputs["aaa.md"] = inputs["current.md"]
        for name, data in inputs.items():
            (self.inp / name).write_text(data, encoding="utf-8")
            (self.inp / name).chmod(0o644)
        self.addCleanup((self.inp / "locked.txt").chmod, 0o600)
        (self.inp / "locked.txt").chmod(0)
        (self.inp / "private.txt").chmod(0o400)
        self.kb = self.out / "kb_index.json"

    def index(self, *flags, expect=0):
        (self.inp / "case.json").write_bytes(encode(self.case))
        self.command(SCRIPTS / "index_corpus.py", *self.common, *flags, expect=expect)

    def search(self, cmd, *flags, expect=0):
        return self.command(SCRIPTS / "search_kb.py", cmd, "--index", self.kb, *flags, expect=expect)

    def op(self, cmd, *flags, expect=0):
        return self.command(SCRIPTS / "search_kb.py", cmd, *self.common, *flags, expect=expect)

    def verify(self, expect=0):
        data = encode(self.result)
        (self.out / "result.json").write_bytes(data)
        self.command(SCRIPTS / "verify_qa.py", *self.common, expect=expect)
        self.assertEqual((self.out / "result.json").read_bytes(), data, "Native result mutated")
        report = json.loads((self.out / "citation_audit.json").read_bytes())
        self.assertIs(report["overall_pass"], expect == 0)
        return report

    def replay(self, expect=0):
        return json.loads(self.command(self.out / "replay_verify.py", "--output-dir", self.out,
                                       "--input-dir", self.inp, expect=expect))

    def mutate_link(self, patches):
        for change in patches:
            with self.subTest(change=change):
                self.result["responses"]["Q1"]["citations"] = [change]
                self.verify(2)

    def test_grouped_citation_assembly_and_invalid_selection(self):
        self.index()
        ids = {c["rel_path"]: c["chunk_id"] for c in json.loads(self.kb.read_bytes())["chunks"] if c["locator"] == "L2"}
        pick = {"Q1":[{"chunk":ids["current.md"],"start":15},ids["old.md"]]}
        group = json.loads(self.search("cite-batch","--selections",json.dumps(pick),"--log-dir",self.out))
        self.assertEqual(group["Q1"][0]["verbatim_quote"], "35 ms")
        self.assertEqual(group["Q1"][1]["citation_role"], "historical_comparison")
        self.result["responses"]["Q1"]["citations"] = group["Q1"]
        self.assertEqual(len(self.verify()["verified_evidence_ledger"]),2)
        self.search("cite-batch", "--selections", '{"Q1":["BAD"]}', expect=1)
        self.search("cite-batch", "--selections", '{"Q1":[{"chunk":"X","start":true}]}', expect=1)

    def test_native_ledger_hash_and_replay(self):
        self.index()
        evidence = self.verify()["verified_evidence_ledger"]
        self.assertEqual(len(evidence), 1)
        ev = evidence[0]
        self.assertEqual(ev["json_path"], "/responses/Q1/citations/0")
        self.assertEqual(ev["verified_locators"], ["L2"])
        self.assertEqual(ev["char_span"], [0,20])
        self.assertEqual(ev["quote_sha256"], hashlib.sha256(b"exposure_time: 35 ms").hexdigest())
        self.assertEqual(ev["source_sha256"], hashlib.sha256((self.inp/"current.md").read_bytes()).hexdigest())
        self.assertTrue(self.replay()["replay_pass"])
        (self.out / "new.txt").write_text("extra")
        self.replay(1)
        (self.out / "new.txt").unlink()
        (self.inp / "current.md").write_text("changed")
        self.replay(1)
        self.verify(2)

    def test_closed_strings_via_pointer_and_wrong_target(self):
        self.case["output_contract"]["properties"]["responses"]["additionalProperties"] = {"type":"string"}
        self.index()
        self.result["responses"]["Q1"] = "35 ms"
        self.verify(2)
        mapping = [dict(question_id="Q1", pointer="/responses/Q1", citations=[link()])]
        side = self.out / "evidence_map.json"
        side.write_bytes(encode(mapping))
        audit = self.verify()
        self.assertEqual(audit["answer_coverage"][0]["evidence_indices"], [0])
        self.replay()
        for ptr in ["/responses/Q2","/case_id","/status"]:
            mapping[0]["pointer"] = ptr
            side.write_bytes(encode(mapping))
            self.verify(2)

    def test_nested_link_parent_quotes_and_multiple_claims(self):
        self.index()
        a = self.result["responses"]["Q1"]
        a.pop("citations")
        a["claims"] = [dict(claim="Exposure 35 ms", citations=[{"source":{"file":"current.md", "locator":"L2"}, "quote":"35 ms"}]),
                       dict(claim="Power 10² W/m²", file_path="current.md", locator="L3", quotes=["10² W/m²"])]
        assessed = self.verify()
        self.assertEqual(len(assessed["answer_coverage"]), 3)
        del a["claims"][1]["quotes"]
        self.verify(2)

    def test_duplicate_wrong_id_and_empty_answers(self):
        self.case["output_contract"]["properties"]["responses"] = {"type":"array"}
        (self.inp / "task.md").write_text("1. (Q2) What did the draft state?\n- Report blocked files.\n")
        self.index()
        first = dict(id="Q1", **row(link()))
        second = dict(id="Q2", answer="42 ms", citations=[link("old.md","L2","42 ms",citation_role="historical_target")])
        self.result["responses"] = [first, second]
        self.verify()
        for bad in [first,dict(second,id="Q3"),dict(second,answer=" "),dict(second,citations=[]),None]:
            self.result["responses"] = [first,bad]
            self.verify(2)

    def test_support_status_evidence_requirements(self):
        self.index()
        absent = dict(answer="No price.", support_status="insufficient_or_absent",
                      missing_evidence="cost", searched_scope=["current.md","old.md"])
        blocked = dict(answer="Unavailable", support_status="blocked_by_access_or_format", blocked_files=["locked.txt"],
                       recovery_action="Request authorized access.")
        partial = dict(absent, support_status="partially_supported", answer="35 ms, cost unknown.", citations=[link()])
        conflicting = dict(answer="Differing values", support_status="conflicting_evidence",
                           citations=[link(),link("old.md","L2","42 ms",citation_role="historical_comparison")])
        for record in (absent,blocked,partial,conflicting):
            self.result["responses"]["Q1"] = record
            self.verify()
        for record in [dict(absent,missing_evidence=""),dict(absent,searched_scope=["fake.md"]),
                       dict(blocked,blocked_files=["current.md"]),dict(blocked,recovery_action=""),
                       dict(partial,citations=[]),dict(conflicting,citations=[link(),link()])]:
            self.result["responses"]["Q1"] = record
            self.verify(2)

    def test_exact_quote_role_coordinate_and_path(self):
        self.index()
        self.mutate_link([dict(link(),file_path="../current.md"),dict(link(),file_path="bad/current.md"),
                          dict(link(),locator="P99"),dict(link(),locator="L2garbage"),dict(link(),line=1),
                          dict(link(),locator=""),dict(link(),page=False),dict(link(),quote="another value"),
                          dict(link(),source_sha256="0"*64),dict(link(),citation_role={}),
                          link("current.md","L3","102 W/m²"),link("current.md","L3","W/m² β"),
                          link("old.md","L2","42 ms",citation_role="primary_evidence",version_label="old"),
                          link("old.md","L2","42 ms",citation_role="historical_comparison",version_label="current"),
                          {"file_path":"current.md","verbatim_quote":"35 ms"},link(quote=""),None])

    def test_explicit_authority_conflict(self):
        (self.inp / "admin.md").write_text("current.md is canonical.\ncurrent.md is retracted.\n")
        self.index()
        auth = json.loads(self.kb.read_bytes())["version_authority"]
        self.assertEqual(auth["current.md"]["role"], "conflict")
        self.verify(2)
        self.result["responses"]["Q1"] = dict(answer="Administrative conflict over 35 ms",support_status="conflicting_evidence",
                citations=[link(citation_role="conflict_evidence"),link("admin.md","L2","current.md is retracted.")])
        self.verify()

    def test_csv_exact_multiline_and_no_fake_locator(self):
        (self.inp/"t.csv").write_bytes('sample,note\r\nA,"foo\r\nbar"\r\n'.encode())
        self.index()
        valid = link("t.csv", "L2-L3", 'A,"foo\nbar"')
        self.result["responses"]["Q1"] = dict(answer="Note for sample A",citations=[valid])
        self.verify()
        self.mutate_link([dict(valid, locator=loc) for loc in ("L2","L3","L2-L4","L1-L3")])

    def test_real_page_slide_cell_and_paragraph(self):
        fixture_office(self.inp)
        self.index()
        data = [link("report.pdf","P2:Para1","Measured gain 4.80 dB"),
                link("slides.pptx","Slide:2 Para:1","72.5 hours"),
                link("data.xlsx","Sheet:Lab, 1 Row:17","4.80",cell="C17"),
                link("table.docx","Table:1 Row:1","27",cell="cell 2 paragraph 2"),
                link("table.docx","Para:2","Report")]
        self.result["responses"]["Q1"] = dict(answer="4.80 dB, 72.5 hours, table 27.", citations=data)
        self.verify()
        self.mutate_link([dict(data[0],page=1),dict(data[1],locator="Slide:17 Para:1"),
                          dict(data[2],cell="A17"),dict(data[2],cell="B17"),dict(data[2],verbatim_quote="C17=4.80"),
                          dict(data[3],cell="cell 2 paragraph 1"),dict(data[3],verbatim_quote="2 / 27"),
                          dict(data[3],locator="Table:2 Row:1"),dict(data[4],locator="Para:1")])
        hits = json.loads(self.search("search","--query","gain db","--ext",".xlsx"))["hits"]
        found = next(h for h in hits if h["row"] == 17)
        self.assertEqual(found["header_locator"],"Sheet:Lab, 1 Row:1")
        selected = json.loads(self.search("cite","--chunk",found["chunk_id"],"--cell","C17"))
        self.assertEqual(selected["verbatim_quote"],"4.80")
        self.assertEqual(selected["cell"],"C17")

    def test_policy_isolation_including_query_log_diff_and_copy(self):
        self.index()
        self.search("search","--query","TOP_SECRET_ALPHA","--log-dir",self.out)
        self.search("read","--doc","secret.md",expect=1)
        self.command(SCRIPTS/"search_kb.py","diff","--input",self.inp,"--a","secret.md","--b","current.md",expect=1)
        self.op("op-copy","--src","secret.md","--dst","leak.txt",expect=1)
        self.verify()
        for directory in (self.work, self.out):
            for fp in directory.rglob("*"):
                if fp.is_file():
                    for marker in (b"TOP_SECRET_ALPHA",b"PRIVATE_CANARY",b"BLINDED_TOKEN"):
                        self.assertNotIn(marker, fp.read_bytes(), fp)
        self.mutate_link([link("secret.md","L2","TOP_SECRET_ALPHA")])
        self.assertNotIn(b"TOP_SECRET_ALPHA", (self.out/"citation_audit.json").read_bytes())

    def test_canonical_duplicate_history_search_receipt_and_exact_reads(self):
        self.index()
        hit = json.loads(self.search("search","--query","exposure time"))["hits"][0]
        self.assertEqual(hit["rel_path"], "current.md")
        self.assertEqual(hit["duplicate_aliases"],["aaa.md"])
        hist = json.loads(self.search("search","--query","exposure time","--version","historical"))["hits"]
        self.assertEqual([h["rel_path"] for h in hist],["old.md"])
        batch = json.loads(self.search("batch-search","--queries-json",self.inp/"case.json"))
        self.assertEqual(batch["batch_count"], 2)
        self.assertEqual(batch["results"][1]["hits"][0]["locator"],"L3")
        self.search("read","--doc","rent.md",expect=1)
        self.search("read","--doc","current.md","--start","700",expect=1)
        self.verify()
        log = self.out/"operations_log.json"
        ops = json.loads(log.read_bytes())
        self.assertEqual([op["question_id"] for op in ops if op["op"]=="kb_search"],["Q1","S1"])
        ops[-1]["hit_ids"] = ["invented"]
        log.write_bytes(encode(ops))
        self.verify(2)

    def test_required_alias_and_verified_recovery_are_routable(self):
        self.case["operations"] = [dict(action="restore",source="current.md",destination="recovered/copy.txt"),
                                   dict(op="alias",src="aaa.md",dst="map/alias",canonical="recovered/copy.txt")]
        self.index()
        self.verify(2)
        self.op("op-copy","--src","current.md","--dst","recovered/copy.txt")
        self.verify(2)
        for _ in range(2):
            self.op("op-alias","--src","aaa.md","--dst","map/alias","--canonical","recovered/copy.txt","--namespace","output")
        self.assertEqual((self.out/"recovered/copy.txt").read_bytes(),(self.inp/"current.md").read_bytes())
        self.assertIn("35 ms",self.search("read","--doc","map/alias"))
        self.assertEqual(json.loads(self.search("search","--query","exposure","--path","map/alias"))["hits"][0]["rel_path"],"current.md")
        self.index()
        self.assertEqual(len(json.loads(self.kb.read_bytes())["repairs"]),2)
        self.verify()
        self.replay()
        ptr = self.out/"map/alias"
        original = ptr.read_bytes()
        ptr.write_bytes(encode(dict(json.loads(original),canonical_target="aaa.md")))
        self.replay(1)
        self.search("read","--doc","map/alias","--locator","L2",expect=1)
        self.search("search","--path","map/alias","--query","exposure",expect=1)
        self.verify(2)
        ptr.write_bytes(original)
        self.verify()
        (self.out/"recovered/copy.txt").write_text("stale")
        self.search("read","--doc","map/alias",expect=1)
        self.search("read","--doc","recovered/copy.txt",expect=1)
        self.replay(1)
        self.verify(2)

    def test_literal_locator_preserves_blank_line_positions(self):
        (self.inp/"lines.md").write_text("header\n\nvalue 1\nvalue 2\n")
        self.index()
        data = self.search("read","--doc","lines.md","--locator","L3")
        self.assertIn("value 1",data)
        self.assertNotIn("value 2",data)
        self.search("read","--doc","lines.md","--locator","L2",expect=1)
        self.search("read","--doc","lines.md","--locator","L3","--start","3",expect=1)
        self.search("read","--doc","lines.md","--end","-1",expect=1)
        self.verify()

    def test_repair_confinement_and_modes(self):
        self.index()
        (self.out/"taken").write_text("unchanged")
        for dst in [".","/","../escape","result.json","taken","kb_index.json"]:
            self.op("op-copy","--src","current.md","--dst",dst,expect=1)
        self.assertEqual((self.out/"taken").read_text(),"unchanged")
        for src, canonical in [("current.md","current.md"),("current.md","admin.md"),("locked.txt","old.md")]:
            self.op("op-alias","--src",src,"--canonical",canonical,"--dst","bad.json",expect=1)
        self.op("op-copy","--src","private.txt","--dst","owner")
        self.assertEqual((self.out/"owner").stat().st_mode & 0o777,0o400)
        self.verify()
        (self.out/"owner").chmod(0o644)
        self.verify(2)

    def test_no_false_preview_or_stale_index(self):
        self.index()
        self.verify()
        kb = json.loads(self.kb.read_bytes())
        kb["chunks"][0]["text"] = "bad data"
        self.kb.write_bytes(encode(kb))
        self.verify(2)
        self.index()
        self.verify()
        (self.out/"figure.svg").write_text("<svg/>")
        (self.out/"figure.pdf").write_bytes(_make_minimal_pdf(["Unrelated"]))
        self.verify(2)
        self.replay(1)

    def test_control_change_requires_new_run(self):
        self.index()
        self.verify()
        original = {p.name:p.read_bytes() for p in self.out.iterdir()}
        self.case["questions"]["Q2"] = "Which instrument?"
        self.index(expect=1)
        self.assertEqual(original, {p.name:p.read_bytes() for p in self.out.iterdir()})
        self.replay(1)

    def test_hard_brief_and_oversized_unit(self):
        for file in self.inp.glob("*"):
            if file.name != "locked.txt":
                file.unlink()
        for i in range(8):
            (self.inp/f"d{i}.txt").write_text("X"*100000 + "尾字")
        self.index("--max-brief-chars","4096")
        self.assertLessEqual(len((self.work/"corpus_brief.md").read_text()),4096)
        self.assertIn("尾字",self.search("read","--doc","d1.txt","--offset","100000"))


    def test_administrative_redirect_vs_byte_alias(self):
        self.index()
        self.op("op-alias","--src","old.md","--canonical","current.md","--dst","redirect")
        ptr = json.loads((self.out/"redirect").read_bytes())
        self.assertIs(ptr["exact_byte_match"], False)
        self.assertEqual(ptr["alias_kind"], "administrative_redirect")
        self.assertEqual(ptr["original_sha256"], hashlib.sha256((self.inp/"old.md").read_bytes()).hexdigest())
        self.assertEqual(ptr["canonical_sha256"],hashlib.sha256((self.inp/"current.md").read_bytes()).hexdigest())
        self.assertIn("35 ms",self.search("read","--doc","redirect"))
        self.assertIn("42 ms",self.search("read","--doc","old.md"))
        self.op("op-alias","--src","current.md","--canonical","aaa.md","--dst","mirror",expect=1)
        self.verify()
        self.replay()

    def test_numeric_id_closed_contract_and_malformed_native_json(self):
        self.index()
        self.result["case_id"] = False
        self.verify(2)
        self.result.update(case_id=0,extra=True)
        self.verify(2)
        del self.result["extra"]
        self.result["responses"]["Q1"]["answer"] = "Exposure is 777 ms"
        advisory = self.verify()
        self.assertTrue(any("quantity" in x for x in advisory["warnings"]))
        for malformed in [b'{"case_id":0,"case_id":2}',b'{"case_id":NaN}',b'null']:
            (self.out/"result.json").write_bytes(malformed)
            self.command(SCRIPTS/"verify_qa.py", *self.common, expect=2)
            self.assertEqual((self.out/"result.json").read_bytes(), malformed)

    def test_missing_chunk_rows_empty_index_and_log_corruption(self):
        self.index()
        self.verify()
        backup = self.kb.read_bytes()
        k = json.loads(backup)
        for bad in [{}, dict(k,chunks=[]), dict(k,chunks=k["chunks"][1:]),dict(k,version_authority={})]:
            self.kb.write_bytes(encode(bad))
            self.verify(2)
            self.replay(1)
        self.kb.write_bytes(backup)
        for ops in [[],[None],[{"op":"alias","status":"ok","src":"aaa.md","dst":"absent"}]]:
            (self.out/"operations_log.json").write_bytes(encode(ops))
            self.verify(2)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CorpusCLI)
    suite.addTests(unittest.defaultTestLoader.discover(str(SKILL_DIR / "eval_kit"), pattern="test_*.py"))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"Local QA checks: {result.testsRun} run, {len(result.skipped)} skipped")
    raise SystemExit(0 if result.wasSuccessful() and not result.skipped else 1)
