#!/usr/bin/env python3
"""Offline experimental attribution CLI. Python 3.9+."""
import argparse
import json
import math
from pathlib import Path
from statistics import median
import sys
import tempfile

sys.dont_write_bytecode = True
from engine import analyze, brief, dump, evidence_text, inventory, read, sha, workorder
from delivery import assemble, bundle


def write(folder,name,text):
    folder.mkdir(parents=True,exist_ok=True)
    dst = folder/name
    if dst.is_symlink():
        raise ValueError("Refuse linked destination "+name)
    # Atomic replacement keeps the last checkpoint readable during assembly.
    with tempfile.NamedTemporaryFile(mode="w",dir=folder,encoding="utf8",delete=False) as f:
        f.write(text)
    Path(f.name).replace(dst)


def save_result(output,result):
    write(output,"result.json",dump(result)+"\n")


def distinct(root,*folders):
    for folder in folders:
        if root==folder or root in folder.parents:
            raise ValueError("Work and output must be outside the input tree")


def inspect(args):
    root,work,out = args.input,args.work,args.output
    distinct(root,work,out)
    case,task,blockers = workorder(root)
    save_result(out,dict(case_id=case.get("case_id","unknown"),status="partial",anomalies=[],trends=[],
                         uncertainty=blockers+["Inspection underway. No conclusions yet."]))
    facts = analyze(root)
    text = dump(facts)+"\n"
    write(work,"facts.json",text)
    write(work,"session.json",dump(dict(input=str(root),facts_sha256=sha(text.encode())))+"\n")
    write(work,"evidence_index.jsonl",evidence_text(facts))
    write(work,"review_brief.md",brief(facts))
    result,d = assemble(facts,{},early=True)
    save_result(out,result)
    print(dump(dict(status="partial",pathways=facts["pathways"],anomalies=len(d["anomalies"]),
                    blockers=d["blockers"],native_gaps=d["verification"]["must_fix"],review="review_brief.md")))


def finish(args):
    work,out = args.work,args.output
    session = read(work/"session.json")
    root = Path(session["input"]).resolve()
    distinct(root,work,out)
    problems = []
    if sha((work/"facts.json").read_bytes())!=session["facts_sha256"]:
        problems.append("Changed facts or citation coordinates. Rerun inspect.")
        facts = analyze(root)
    else:
        facts = read(work/"facts.json")
    if (work/"evidence_index.jsonl").read_bytes()!=evidence_text(facts).encode():
        problems.append("Evidence index changed. Rerun inspect.")
    if {x["source_file"]:x["sha256"] for x in facts["sources"]}!={x["source_file"]:x["sha256"] for x in inventory(root)}:
        problems.append("Input inventory changed. Rerun inspect.")
    review = {}
    if args.review or (work/"agent_review.json").exists():
        try:
            review = read(args.review or work/"agent_review.json")
            if not isinstance(review,dict):
                raise ValueError("review must be an object")
        except (ValueError,OSError) as exc:
            problems.append("Invalid review · "+str(exc))
            review = {}
    try:
        files,verdict = bundle(facts,review,problems)
    except (ValueError,TypeError,AttributeError,KeyError) as exc:
        files,verdict = bundle(facts,{},problems+["Invalid review data · "+str(exc)])
    for name,text in files.items():
        write(out,name,text)
    print(dump(dict(verdict,scientific_uncertainty=verdict["scientific_uncertainty"][:6],
                    uncertainty_count=len(verdict["scientific_uncertainty"]))))


def replay(args):
    out = args.output
    manifest = read(out/"replay_manifest.json")
    files,review = bundle(analyze(args.input),manifest["review"])
    issues = list(review["must_fix"])
    for name,text in files.items():
        p = out/name
        if p.is_symlink() or not p.is_file() or p.read_bytes()!=text.encode():
            issues.append(name+" differs from raw-input replay")
    print(dump(dict(replay_pass=not issues,issues=issues,status=review["status"])))
    return int(bool(issues))


def calculate(args):
    jobs = read(Path(args.batch[1:])) if args.batch.startswith("@") else json.loads(args.batch)
    if isinstance(jobs,dict):
        jobs = jobs.get("jobs",[jobs])
    results = []
    for job in jobs:
        try:
            op = job.get("op","experiment")
            if op in ("experiment","sensitivity","paired"):
                facts = analyze(args.input,job)
                keys = ("sensitivity","paired_comparisons","conflicts","groups","runs","anomalies","blockers","limits")
                results.append({k:facts.get(k,[]) for k in keys})
            elif op=="stats":
                nums = [float(v) for v in job["values"]]
                med = median(nums)
                results.append(dict(n=len(nums),mean=math.fsum(nums)/len(nums),median=med,
                                    mad=median(abs(v-med) for v in nums)))
            else:
                results.append(dict(error="unknown operation "+str(op)))
        except (KeyError,ValueError,TypeError,ArithmeticError) as exc:
            results.append(dict(error=str(exc)))
    print(dump(results))


def evidence(args):
    n = 0
    with (args.work/"evidence_index.jsonl").open(encoding="utf8") as f:
        for line in f:
            if args.query.casefold() in line.casefold():
                print(line.rstrip())
                n += 1
                if n>=args.limit:
                    break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(required=True)
    for fn in (inspect,finish,evidence,calculate,replay):
        ap = subs.add_parser(fn.__name__)
        ap.set_defaults(fn=fn)
        for name,path in (("input","/input"),("work","/app/work"),("output","/app/output")):
            ap.add_argument("--"+name,type=lambda s:Path(s).resolve(),default=path)
        if fn==finish:
            ap.add_argument("--review",type=Path)
        if fn==calculate:
            ap.add_argument("--batch",required=True)
        if fn==evidence:
            ap.add_argument("--query",default="")
            ap.add_argument("--limit",type=int,default=10)
    args = parser.parse_args()
    try:
        return args.fn(args)
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as exc:
        print(dump(dict(status="partial",must_fix=[str(exc)],replay_pass=False)))
        return 1


if __name__=="__main__":
    sys.exit(main())
