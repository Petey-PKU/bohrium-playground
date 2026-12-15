#!/usr/bin/env python3
"""Portable, offline illustration with known source values and tamper controls."""
import argparse
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT/"scripts/audit.py"


def require(ok, detail):
    if not ok:
        raise AssertionError(detail)


def runner(root,source):
    work,out = root/"work",root/"output"
    def call(op,*args,code=0):
        cmd = [sys.executable,"-B","-W","error",str(CLI),op,"--work",str(work),"--output",str(out)]
        if op!="finish":
            cmd += ["--input",str(source)]
        p = subprocess.run(cmd+list(args),capture_output=True,text=True,timeout=60)
        require(p.returncode==code and not p.stderr,op+" "+p.stdout+p.stderr)
        return json.loads(p.stdout)
    return call


def example(root):
    out = root/"output"
    call = runner(root,ROOT/"examples/input")
    require(call("inspect")["status"]=="partial","checkpoint")
    require(json.loads((out/"result.json").read_bytes())["status"]=="partial","partial result")
    verdict = call("finish")
    require(verdict["status"]=="completed" and not verdict["must_fix"] and not verdict["warnings"],verdict)
    files = {p.name:p.read_bytes() for p in out.iterdir()}
    result = json.loads(files["result.json"])
    ledger = json.loads(files["calculation_ledger.json"])
    rows = list(csv.DictReader(io.StringIO(files["attribution_checklist.csv"].decode())))
    md = files["anomaly_report.md"].decode()
    for name,b in files.items():
        if name.endswith(".json"):
            require(b.startswith(b'{\n  "') and b.endswith(b"\n}\n"),name)
    a,b = result["anomalies"]
    require(a["specimen_id"]=="V05" and a["original_coordinate"]=="row:6" and a["observed"]==21,"location")
    require(b["kind"]=="paper_value_conflict" and b["baseline"]==12 and b["paper"]["original_coordinate"]=="line:2","claim")
    trend, = ledger["trends"]
    require(trend["mean"]==71/6 and trend["without_flagged_mean"]==10,"sensitivity")
    require(len(rows)==2 and all(r["calculation_id"] in ledger["calculation_index"] and r["calculation_id"] in md
                                 and r["owner"] and r["if_confirmed"]!=r["if_rejected"] for r in rows),"owner queue")
    require(call("evidence","--query","row:6")["quote_or_value"]=="V05,21.0","transcription")
    stats, = call("calculate","--batch",'[{"op":"stats","values":[9.8,10,10.1,10.2,21,9.9]}]')
    require(stats["median"]==10.05 and abs(stats["mad"]-0.15)<1e-12,stats)
    require(call("replay")["replay_pass"],"raw-input replay")
    (out/"result.json").write_bytes(files["result.json"]+b" ")
    require(not call("replay",code=1)["replay_pass"],"detect changed artifact")
    call("finish")
    require(files=={p.name:p.read_bytes() for p in out.iterdir()},"deterministic recovery")
    print(json.dumps(dict(illustration=result["case_id"],raw=a["observed"],draft=b["baseline"],
                          mean=trend["mean"],without_flagged_mean=trend["without_flagged_mean"],
                          replay="pass",tamper_detection="pass"),indent=2))


def workbook(path,sheets):
    """Small OOXML fixtures with explicit physical rows and inline strings."""
    names,rels = [],[]
    ns = "http://schemas.openxmlformats.org/"
    with zipfile.ZipFile(path,"w") as z:
        for j,(name,rows) in enumerate(sheets.items(),1):
            names.append(f'<sheet name="{name}" sheetId="{j}" r:id="s{j}"/>')
            rels.append(f'<Relationship Id="s{j}" Target="worksheets/{j}.xml"/>')
            data = []
            for n,row in rows.items():
                cells = "".join(f'<c r="{chr(65+i)}{n}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>'
                                for i,v in enumerate(row))
                data.append(f'<row r="{n}">{cells}</row>')
            z.writestr(f"xl/worksheets/{j}.xml","<worksheet><sheetData>"+"".join(data)+"</sheetData></worksheet>")
        z.writestr("xl/workbook.xml",f'<workbook xmlns:r="{ns}officeDocument/2006/relationships"><sheets>'+
                   "".join(names)+"</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels","<Relationships>"+"".join(rels)+"</Relationships>")


def regression(root):
    states = {"pending_verification","hold_for_review","conflict_open","reconciled","blocked_missing_data"}
    def fixture(name,**case):
        folder = root/name
        source = folder/"input"
        source.mkdir(parents=True)
        (source/"case.json").write_text(json.dumps(dict(case_id=name,**case)))
        return source,runner(folder,source)

    def audit(path,call,review=None):
        if review is None:
            require(not call("inspect")["blockers"],path)
        else:
            (path.parent/"work/agent_review.json").write_text(json.dumps(review))
        result = call("finish")
        require(result["status"]=="completed" and not result["must_fix"] and not result["warnings"],result)
        out = path.parent/"output"
        ledger = json.loads((out/"calculation_ledger.json").read_bytes())
        with (out/"attribution_checklist.csv").open(newline="") as f:
            rows = list(csv.DictReader(f))
        require(all(r["status"] in states for r in rows),"F12 workflow states")
        return ledger,rows,(out/"anomaly_report.md").read_text()

    path,call = fixture("bending")
    register = {1:["specimen_id","group","peak_N"]}
    for i,peak in enumerate([0,10,10,14,6,6]):
        register[i+2] = [f"P{i}","control" if i<3 else "test",peak]
        raw = ["Displacement (mm),Load (N)"]
        for j in range(13):
            y = peak*min(1,j/4,(12-j)/4) if i==3 else peak*(1-abs(6-j)/6)
            raw.append(f"{j},{y:.4f}")
        (path/f"P{i}.csv").write_text("\n".join(raw)+"\n")
    workbook(path/"list.xlsx",{"Register":register})
    ledger,rows,md = audit(path,call)
    require(ledger["summary"]["sheets"]==1,"F04 register inventory")
    points = {e["original_coordinate"]:e["quote_or_value"] for e in ledger["evidence"] if e["source_file"]=="P3.csv"}
    require([points["row:"+str(n)] for n in (5,6,10,11)]==["3,10.5000","4,14.0000","8,14.0000","9,10.5000"],
            "F03 plateau and shoulders")
    contrast, = [s for s in ledger["sensitivity"] if s.get("reference_group")]
    require(contrast["ordering"]=="flips" and {s["specimen_id"]:s["ordering"] for s in contrast["individual_exclusions"]}
            =={"P0":"flips","P3":"flips"},"F03 single and joint ordering")
    require("ADC" in md and "confirmed adc clipping" not in md.lower() and "biolog" not in md.lower(),"F15/F17 waveform")

    path,call = fixture("records",thresholds={"Set!B":{"max":5}})
    workbook(path/"source.xlsx",{"Set":{1:["sample_id","Signal (mV)"],3:["D1",2],6:["D2",7],8:["D3",3]},
                                 "Limits":{1:["Parameter","Value","Unit"],4:["Threshold",5,"mV"]}})
    (path/"draft.md").write_text("Set!B6 was 3 mV.\nIn Set, n=4.\nLimits!B4 threshold was 5 mV.\n")
    ledger,rows,md = audit(path,call)
    require(ledger["summary"]["sheets"]==2,"F04 workbook inventory")
    coords = {e["evidence_id"]:e["original_coordinate"] for e in ledger["evidence"]}
    require({"Set!A3","Set!A6","Set!A8","Limits!B4","Limits!C4","/thresholds/Set!B/max"}<=set(coords.values()),
            "F16 population and governing limits")
    detail,count,limit = ledger["reconciliation"]
    require([coords[e["evidence_id"]] for e in count["population_evidence"]]==["Set!A3","Set!A6","Set!A8"],
            "F16 count membership")
    for n,r in enumerate((detail,count,limit),1):
        require(coords[r["raw_evidence_id"]]==r["original_coordinate"] and coords[r["paper_evidence_id"]]==f"line:{n}",
                "F16 raw and paper links")
    text = (md+json.dumps(ledger)).lower().replace("_"," ")
    require("above review limit" in text and "reported once" in text and
            "outside specification" not in text and "measured once" not in text,"F15 wording")
    for a in ledger["anomalies"]:
        require(len({c["hypothesis"] for c in a["causes"]})==len(a["causes"]) in (2,3)
                and "biolog" not in str(a["causes"]).lower(),"F17 distinct mechanisms")
    claim = next(a["claim_id"] for a in ledger["anomalies"] if a["kind"]=="paper_value_conflict")
    custom = [dict(hypothesis="Offset import",support="Adjacent value matches",counter="Verify export order"),
              dict(hypothesis="Earlier draft",support="Check revision trail",counter="Compare dated input hashes")]
    note = "Compare archived versions."
    ledger,rows,md = audit(path,call,{"findings":{claim:dict(assessment=note,competing_causes=custom)}})
    changed = next(a for a in ledger["anomalies"] if a["claim_id"]==claim)
    require([c["hypothesis"] for c in changed["causes"]]==[c["hypothesis"] for c in custom],"F17 replacement")
    require(any(r["claim_id"]==claim and note in r["finding"] and r["status"]=="conflict_open" for r in rows),
            "F12 keep prose in finding")

    path,call = fixture("folds",experiment=dict(dataset="x.csv",target="label",splits=2,seed=2,shuffle=False,
                                               estimators=[{"name":"kNN","k":2}]))
    (path/"x.csv").write_text("x,label\n1.0,A\n0.2,A\n0.1,A\n0.3,A\n1.0,B\n0.9,B\n1.2,B\n1.1,B\n")
    ledger,rows,md = audit(path,call)
    run = ledger["runs"][0]
    v = run["neighbor_geometry"][0]
    require(v["row"] in run["error_rows"] and len(v["neighbors"])==2 and
            [(p["row"],Decimal(p["squared_distance"])) for p in v["neighbors"]+[v["first_excluded"]]]
            ==[(7,Decimal(".01")),(9,Decimal(".01")),(5,Decimal(".49"))],"F11 exact voting and excluded neighbors")
    require(run["sample_id_column"] is None and all(k in md.lower() for k in
            ("id-less","feature","row","timestamp","log","frozen","regenerat")),"F11 provenance and strata")
    jobs = [dict(label_corrections={"2":"B"},split_policy=p) for p in ("frozen_indices","regenerated_strata")]
    frozen,new = call("calculate","--batch",json.dumps(jobs))
    require(frozen["runs"][0]["test_indices"]==run["test_indices"]==[0,2,4,6] and
            new["runs"][0]["test_indices"]==[0,1,3,5,7] and
            all(x["runs"][0]["actual"][0]=="B" for x in (frozen,new)),"F11 corrected-label split policies")
    print("Gate 2 portable checks passed · F03 F04 F11 F12 F15 F16 F17")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work",type=Path,help="Existing scratch parent")
    ap.add_argument("--full",action="store_true",help="Also run the independent checkout tests")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(dir=args.work) as folder:
        example(Path(folder))
        regression(Path(folder))
    if args.full:
        suite = ROOT.parents[1]/"local_tests/test_8354c69a_v4.py"
        if not suite.is_file():
            ap.error("--full requires the development checkout")
        subprocess.run([sys.executable,"-B","-W","error",str(suite)],check=True)
    print("PASS")


if __name__=="__main__":
    main()
