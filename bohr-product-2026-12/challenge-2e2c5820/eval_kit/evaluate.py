#!/usr/bin/env python3
"""Run the portable example and handoff regressions without external dependencies."""
import argparse
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT/"scripts/audit.py"


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def run(root, case, task, paper, enrich=False):
    inp, work, out = [root/k for k in ("input","work","output")]
    inp.mkdir(parents=True)
    (inp/"case.json").write_text(json.dumps(case), encoding="utf8")
    (inp/"task.md").write_text(task, encoding="utf8")
    (inp/"paper.md").write_text(paper, encoding="utf8")

    def call(stage, *extra):
        cmd = [sys.executable,"-B",str(CLI),stage,"--work",str(work),"--output",str(out)]
        if stage != "finish":
            cmd += ["--input",str(inp)]
        p = subprocess.run(cmd + list(extra), capture_output=True, text=True, timeout=45)
        require(p.returncode == 0 and not p.stderr, stage + p.stdout + p.stderr)
        return json.loads(p.stdout)

    require(call("inspect")["status"] == "partial", "Early checkpoint")
    review = {}
    if enrich:
        refs = {e["original_coordinate"]:e["evidence_id"]
                for e in map(json.loads, (work/"evidence_index.jsonl").read_text().splitlines())}
        checks = [dict(domain=d, status="pass", owner="Optics reviewer", summary="Reviewed "+k,
                       action="Record "+k, evidence_ids=[refs["/plans/0/"+k]]) for d,k in
                  [("hypotheses_and_variables","hypothesis"), ("controls","controls"),
                   ("risks_and_contingencies","risks"), ("ethics_and_safety","ethics")]]
        review = dict(plan_updates={"P1":dict(domain_checks=checks, plan_notes=["Tray comparison"]),
                                    "P3":dict(conditions=["Check alignment"])},
                      uncertainty=["Reader drift unknown"], limits=["Single site only"])
    path = work/"agent_review.json"
    path.write_text(json.dumps(review), encoding="utf8")
    report = call("finish","--review",str(path))
    require(not report["must_fix"] and not report["warnings"], str(report))
    require(call("replay")["replay_pass"], "Replay drift")
    files = {p.name:p.read_text(encoding="utf8") for p in out.iterdir()}
    for key in ("result.json","calculation_ledger.json","replay_manifest.json"):
        require(files[key].startswith('{\n  "') and files[key].endswith("\n}\n"), key+" indentation")
    result, ledger = [json.loads(files[k]) for k in ("result.json","calculation_ledger.json")]
    rows = list(csv.DictReader(io.StringIO(files["feasibility_checklist.csv"])))
    md = files["feasibility_report.md"]
    require(len(rows)==7*len(case["plans"]) and all(r["owner"] and r["status"] for r in rows), "Owner checklist")
    index = ledger["calculation_index"]
    def verify(x):
        if isinstance(x, dict):
            if "calculation_id" in x:
                require(x["calculation_id"] in index, "Dangling calculation")
            for v in x.values():
                verify(v)
        elif isinstance(x, list):
            for v in x:
                verify(v)
    verify([ledger,result,rows])
    require(all(r["calculation_id"] in md for r in rows), "Missing domain links")
    require(ledger["limits"] and "PI sign-off" in md and "Advisory" in md, "Release scope")
    conflict, = ledger["conflict_evidence"]
    kept, ignored = conflict["kept"], conflict["ignored"]
    require(kept["authority"]=="organizer_contract" and "reason" not in kept and kept["value"]==40
            and ignored["authority"]=="paper_reference_only" and ignored["source_file"]=="paper.md"
            and "non-binding" in ignored["reason"], "Price authority")
    if enrich:
        for name, text in files.items():
            if name != "replay_manifest.json":
                require(all(s in text for s in ("Optics reviewer","Reviewed controls","Tray comparison",
                                               "Check alignment","Reader drift unknown","Single site only")), name+" enrichment")
    return result, ledger, md


def regress(root, case, paper):
    case = deepcopy(case)
    case["output_contract"] = {"required_fields":["plan_audits","recommended_plan_id","overall_verdict","uncertainty"]}
    case["deadline_hours"] = 40
    case["existing_bookings"] = [dict(equipment="reader",start="2027-04-09T00:00Z",end="2027-04-09T02:00Z")]
    case["parameter_domains"] = {"session":dict(unit="min", allowed_values=[30,45,60])}
    original, = case["plans"]
    case["plans"] = []
    for i in range(1,4):
        plan = deepcopy(original)
        plan.update(plan_id="P"+str(i), version=i, parameters={"session":dict(value=0.5,unit="h")})
        plan["steps"][0]["wait_hours"] = 28
        plan["steps"].append(dict(id="review", depends_on=["scan"],duration_hours=2))
        if i == 2:
            plan["bookings"] = [dict(equipment="reader",start="2027-04-09T01:00Z",end="2027-04-09T05:00Z")]
        case["plans"].append(plan)
    for rule, winner in [("latest_nonblocked","P3"),("feasible_before_conditional","P1")]:
        case["recommendation_policy"] = rule
        result, ledger, md = run(root/rule, case, "Audit all originals.", paper, True)
        a, b, c = ledger["plan_audits"]
        require(a["verdict"]=="feasible" and c["verdict"]=="conditionally_feasible", "Selection fixture")
        require(ledger["recommendation_policy"]==rule and rule in md and result["recommended_plan_id"]==winner, rule)
        cal, = a["arithmetic"]["schedule"]["calendar"]
        require(cal["latest_prep_start"]=="2027-04-07T22:00:00Z" and cal["ready_at_booking"]=="2027-04-09T02:00:00Z"
                and cal["earliest_post_booking_finish"]=="2027-04-09T08:00:00Z" and cal["latest_prep_start"] in md, "Calendar")
        clash, = b["blockers"]
        interval = "2027-04-09T01:00:00Z to 2027-04-09T02:00:00Z (1 h)"
        require(clash["code"]=="BOOKING_CONFLICT_OVERLAP" and interval in clash["detail"] and interval in md, "Intersection")
        cf = a["counterfactual"]
        require(a["revision"] is None and cf["raw_combinations_tested"]==4 and cf["distinct_states_tested"]==3
                and cf["passing_states_count"]==3 and len(cf["trials"])==3, "Equivalent session deduplication")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="also run the checkout's independent Gates 1 and 2")
    parser.add_argument("--work", type=Path, help="scratch parent, defaults to system temporary storage")
    args = parser.parse_args()
    text = (ROOT/"examples/minimal_example.md").read_text(encoding="utf8")
    case, expected = [json.loads(s) for s in re.findall(r"`{3}json\n(.*?)\n`{3}", text, re.S)]
    task, paper = re.findall(r"`{3}text\n(.*?)\n`{3}", text, re.S)
    with tempfile.TemporaryDirectory(dir=args.work) as td:
        root = Path(td)
        result, ledger, md = run(root/"example", case, task, paper)
        require(result==expected, "Example drift "+str(result))
        cf = ledger["plan_audits"][0]["counterfactual"]
        require(cf["distinct_states_tested"]==3 and cf["passing_states_count"]==2 and not cf["unique_minimum"]
                and [t["changes"]["parameters.gain"]["value"] for t in cf["tied_optimal_alternatives"]]==[2,4]
                and all(s in md for s in ("2 dB","4 dB")), "Tied edits")
        required = {"trial_id","changes","total_cost","elapsed_hours","required_samples","remaining_blockers","passes_hard_constraints"}
        require(len(cf["trials"])==3 and all(required <= t.keys() for t in cf["trials"]), "Missing trial records")
        print(json.dumps(result,ensure_ascii=False,indent=2))
        regress(root, case, paper)
        print("Example, portable regressions and replay PASS")
    if args.full:
        tests = ROOT.parents[1]/"local_tests/test_2e2c5820_v4.py"
        if not tests.is_file():
            parser.error("--full requires the development checkout")
        subprocess.run([sys.executable,"-B",str(tests)],check=True)
    print("PASS")


if __name__=="__main__":
    main()
