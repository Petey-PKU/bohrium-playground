#!/usr/bin/env python3
"""Experiment feasibility auditor. Python 3.9+."""
import sys
sys.dont_write_bytecode = True
import argparse
import hashlib
import re
from pathlib import Path
from inputs import Intake, many, dump, loads, read, first, leaves
from science import DOMAINS, Review, convert, domain, power_size, counterfactual, num
from native import normalize, render, problems, merge
from delivery import artifacts, build_ledger

BANNER = "Prospective planning only. No real reservation, approval, purchase or measurement is implied."
RESULT = "result.json"
LEDGER = "calculation_ledger.json"


def write(path, text):
    if path.is_symlink():
        raise ValueError("Refusing symlink " + str(path))
    tmp = path.with_suffix(path.suffix + ".new")
    if tmp.is_symlink():
        raise ValueError("Refusing symlink " + str(tmp))
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def records(obj):
    if isinstance(obj, list):
        for x in obj:
            yield from records(x)
    if isinstance(obj, dict):
        yield obj
        for x in obj.values():
            yield from records(x)


def check_sources(src, *objects):
    by = {(x["source_file"], x["original_coordinate"]): x for x in src.index.values()}
    files = {x["source_file"] for x in src.files}
    errors = []
    for obj in objects:
        for d in records(obj):
            f = d.get("source_file")
            loc = first(d, "original_coordinate locator coordinate")
            if "source_file" in d and (not isinstance(f, str) or f not in files):
                errors.append("unknown source_file " + str(f))
            if loc is not None or "quote_or_value" in d or "verbatim_quote" in d or ("quote" in d and f):
                row = by.get((f, loc))
                value = next((d[k] for k in ("quote_or_value", "verbatim_quote", "quote", "value") if k in d), None)
                if not row or dump(value) != dump(row["quote_or_value"]) or ("evidence_id" in d and d["evidence_id"] != row["evidence_id"]):
                    errors.append(f"evidence mismatch {f}#{loc}")
            for key in many(d.get("evidence_ids")):
                if key not in src.index:
                    errors.append("unknown evidence ID " + str(key))
    return list(dict.fromkeys(errors))


def selection_rule(src, task):
    rule = src.facts.get("recommendation_policy")
    directive = str(rule or task).lower()
    tier = re.search(r"\bfeasible[ _-]+before[ _-]+conditional(?:ly[ _-]+feasible)?\b", directive)
    prefer_tier = tier and not re.search(r"(?:not|never|no|without|unless)\s+(?:use\s+)?[`\"]?$", directive[:tier.start()])
    if prefer_tier:
        return "feasible_before_conditional", "Prefer feasible over conditionally_feasible, then select the latest eligible original."
    return "latest_nonblocked", "Select the latest original with zero hard blockers and verdict feasible or conditionally_feasible. Both tiers have equal priority."


def scope(a, update):
    m = a["arithmetic"]
    stock, compliance = m["samples"], m["compliance"]
    limits = []
    if "required_per_arm" in stock:
        supply = stock.get("available_in_req_unit")
        limits.append(f'Aggregate supply ({supply if supply is not None else "unknown"}) does not establish per-arm eligibility. '
                      f'Verify {stock["required_per_arm"]} per arm and reassess precision after a target change.')
    elif stock.get("available_in_req_unit") is not None:
        margin = stock["available_in_req_unit"] - a["required_samples"]
        limits.append(f'Stock balance {margin} {stock["unit"]} after modeled demand. Confirm coverage for controls and repeats.')
    else:
        limits.append("Stock coverage is unresolved. Confirm demand and supply in compatible units.")
    if compliance["status"] == "approved":
        limits.append("Recorded approval covers the submitted version only. Confirm scope and any amendment separately.")
    else:
        limits.append("Approval or exemption is unverified. Check applicability and dated local clearance before release.")
    limits.extend(m["schedule"].get("calendar_limits", []))
    a["plan_notes"] = many(update.get("plan_notes"))
    a["limits"] = limits + many(update.get("limits"))
    a["uncertainty"] = many(update.get("uncertainty"))


def analyze(src, review, final, closed=False):
    errors = []
    plans, evidence, transitions = [], [], []
    uncertain = src.errors.copy()
    uncertain.extend("Check conflicting " + x["field"] for x in src.conflicts if "ignored_reason" not in x)
    task = "\n".join(str(e["quote_or_value"]) for e in src.index.values() if e["source_file"] == "task.md")
    policy, rule = selection_rule(src, task)
    pi_pending = re.search(r"PI sign[- ]off is pending|still needs? PI sign[- ]off|require PI review before release", task, re.I)
    for p in src.plans:
        update = {}
        for k, val in review.get("plan_updates", {}).items():
            if k == p["version_key"] or k == p["plan_id"] and sum(q["plan_id"] == k for q in src.plans) == 1:
                update = val
        update = dict(update)
        update["conditions"] = many(first(update, "conditions conditions_for_proceeding")) + many(review.get("conditions"))
        if pi_pending:
            update["conditions"].append("Obtain dated PI sign-off for this version before release.")
        notes = review.get("plan_notes", {})
        if isinstance(notes, dict):
            notes = notes.get(p["version_key"], notes.get(p["plan_id"]))
        update["plan_notes"] = many(update.get("plan_notes")) + many(notes)
        seen = set()
        for d in update.get("domain_checks", []):
            if d.get("domain") in seen:
                errors.append("duplicate domain " + str(d.get("domain")))
            seen.add(d.get("domain"))
            d.setdefault("status", "unverified")
            if d.get("domain") not in DOMAINS or d.get("status") not in ("pass", "fail", "unverified"):
                errors.append("unknown domain or status " + str(d))
            if d.get("status") in ("pass", "fail") and (not d.get("evidence_ids") or not d.get("summary")):
                errors.append("supply summary and evidence_ids for " + d["domain"])
        for b in update.get("blockers", []):
            if isinstance(b, dict) and b.get("evidence_ids") is not None and not b["evidence_ids"]:
                errors.append("empty blocker evidence list")
        if update.get("extracted"):
            data, refs = p["data"].copy(), p["refs"].copy()
            for field, entry in update["extracted"].items():
                ids = entry.get("evidence_ids")
                if field in data or not ids or not all(src.index[x]["source_file"] == p["source_file"] for x in ids):
                    errors.append("extraction must cite plan and fill absent field " + field)
                    continue
                passages = " ".join(str(src.index[x]["quote_or_value"]) for x in ids)
                absent = [v for _, v in leaves(entry["value"]) if num(v) is not None and
                          not re.search(r"(?<![\d.])" + re.escape(str(v)) + r"(?![\d.])", passages)]
                if absent:
                    errors.append("extraction values absent at cited coordinates " + dump(absent))
                    continue
                data[field], refs[field,] = entry["value"], ids
            p = dict(p, data=data, refs=refs)
        if errors:
            return {}, errors
        a = Review(p, src.facts, src.refs, update, uncertain).run()
        scope(a, update)
        if final:
            a["revision"], a["counterfactual"] = counterfactual(p, src.facts, src.refs, update, uncertain, a)
        a["calculation_id"] = "C%d" % (len(plans)+1)
        a["evidence"] = []
        for j, check in enumerate(a["domain_checks"], 1):
            claim = a["calculation_id"] + "." + str(j)
            check["claim_id"] = claim
            check["calculation_id"] = claim
            for eid in check["evidence_ids"]:
                e = dict(src.index[eid], claim_id=claim, calculation_id=claim,
                         conclusion=check["domain"] + " " + check["status"] + " • " + check["summary"],
                         limitation=check["owner"] + " • " + check["action"])
                a["evidence"].append(e)
                evidence.append(e)
        if plans:
            prev = plans[-1]
            old, new = [set(r["blocker_codes"]) for r in (prev, a)]
            transitions.append(dict(from_key=prev["version_key"], to_key=a["version_key"],
                                    version_transition=prev["verdict"] + " -> " + a["verdict"],
                                    resolved=sorted(old-new), introduced=sorted(new-old),
                                    persisted=sorted(new & old)))
        plans.append(a)
    for k in review.get("plan_updates", {}):
        if len([p for p in src.plans if k in (p["version_key"], p["plan_id"])]) != 1:
            errors.append("unknown or ambiguous plan, use version_key " + str(k))
    eligible = [a for a in plans if not a["blockers"] and a["verdict"] in ("feasible", "conditionally_feasible")]
    if policy == "feasible_before_conditional":
        eligible = [a for a in eligible if a["verdict"] == "feasible"] or eligible
    rec = eligible[-1] if eligible else None
    incomplete = not plans or any(a["verdict"] == "insufficient_information" for a in plans)
    verdict = rec["verdict"] if rec else "insufficient_information" if incomplete else "infeasible"
    conditions = list({dump(c): c for a in plans for c in a["conditions"]}.values())
    status = "completed" if final and not uncertain and not incomplete else "partial"
    limits = [BANNER, "A technical revision does not authorize a start. Confirm PI sign-off and local clearance for the selected version."]
    limits += many(review.get("limits"))
    unresolved = uncertain + many(review.get("uncertainty"))
    scope_limits = limits + [a["plan_id"] + " • " + str(t) for a in plans for t in a["limits"]]
    uncertainty = unresolved + scope_limits
    for a in plans:
        uncertainty.extend(a["plan_id"] + " • " + str(t) for t in a["uncertainty"])
        a["limits"] = limits + a["limits"]
        if closed:
            uncertainty.extend(a["plan_id"] + " • " + str(t) for t in a["plan_notes"] + a["conditions"])
    return dict(case_id=src.case["case_id"], status=status, overall_verdict=verdict,
                recommendation_policy=policy, selection_rule=rule + " Return null if none qualify. Exclude hypothetical repairs.",
                recommended_plan_id=rec["plan_id"] if rec else None, recommended_version_key=rec["version_key"] if rec else None,
                conditions=conditions, plan_audits=plans, version_transition=[t["version_transition"] for t in transitions],
                version_comparison={"transitions": transitions}, evidence=evidence, sources=src.files, conflicts=src.conflicts,
                limits=scope_limits, unresolved=unresolved, uncertainty=uncertainty + ([] if final else ["Preliminary checks only, review and revision search pending"]),
                change_records=["Recomputed from original inputs" if final else "Initial inventory"] + many(review.get("change_records")),
                warnings=src.warnings), errors


def brief(src, core, schema):
    lines = ["# Review " + str(core["case_id"]), "Preliminary. " + BANNER,
             "Native fields " + dump(schema.get("required", [])), "Read case.json for nested constraints.",
             "Task", *[str(v["quote_or_value"]) for v in src.index.values() if v["source_file"] == "task.md"][:20],
             "## Files", *[f'{f["role"]}  {f["source_file"]}' for f in src.files], "## Version checks"]
    for a in core["plan_audits"]:
        lines += ["### " + a["version_key"] + " • " + a["verdict"],
                  f'cost {a["total_cost"]}, hours {a["elapsed_hours"]}, samples {a["required_samples"]}',
                  *[x["code"] + " " + x["detail"][:190] + " " + ",".join(x["evidence_ids"][:3]) for x in a["blockers"]+a["missing_required_info"]]]
        lines.extend(d["domain"] + " • " + " ".join(d["evidence_ids"][:4]) for d in a["domain_checks"])
    lines += ["## Source issues", *src.errors, *src.warnings, *[dump(x)[:300] for x in src.conflicts],
              core["selection_rule"], "Use agent_review.json for plan_updates and native fields. Search evidence_index.jsonl by ID.",
              "finish validates the native contract and citations, then renders all four files. No external validator or custom build needed."]
    return "\n".join(lines) + "\n"


def audit(args):
    w, out = args.work.resolve(), args.output.resolve()
    stage = args.command
    result = out / RESULT
    root = args.input if stage in ("inspect", "replay") else Path(read(w / "state.json")["input"])
    root = root.resolve()
    if any(p == root or root in p.parents for p in (w, out)):
        raise ValueError("work and output must be outside input")
    src = Intake(root)
    schema = normalize(src.case.get("output_contract", {}))
    closed = schema.get("additionalProperties") is False
    if stage == "inspect":
        w.mkdir(parents=True, exist_ok=True)
        out.mkdir(parents=True, exist_ok=True)
        core, _ = analyze(src, {}, False, closed)
        partial = render(core, {}, schema)
        write(result, dump(partial, indent=2)+"\n")
        write(w / "state.json", dump({"input": str(root), "files": src.files}))
        write(w / "review_brief.md", brief(src, core, schema))
        write(w / "evidence_index.jsonl", "".join(dump(e)+"\n" for e in src.index.values()))
        write(w / "facts.json", dump(dict(core, contracts=src.facts)))
        return dict(status="partial", plans=len(src.plans), review=str(w/"review_brief.md"), warnings=src.warnings,
                    unresolved=src.errors, native_pending=problems(partial, schema)[:12])
    if stage == "replay":
        ledger = read(out / LEDGER)
        review = ledger["review"]
    else:
        if src.files != read(w / "state.json")["files"]:
            raise ValueError("Input inventory changed. Inspect again")
        file = args.review or w/"agent_review.json"
        review = read(file) if args.review or file.exists() else {}
    old = read(result)
    custom = first(review, "native custom_output_contract_fields", {})
    errors = check_sources(src, review, old)
    for obj in (old, custom, review):
        if not isinstance(obj, dict) or obj.get("case_id", src.case["case_id"]) != src.case["case_id"]:
            errors.append("wrong case_id or invalid object")
    if errors:
        return {"must_fix": errors}
    core, errors = analyze(src, review, True, closed)
    if errors:
        return {"must_fix": errors}
    managed = set(core) - {"plan_audits"}
    edits = merge({k: v for k, v in old.items() if k not in managed}, custom)
    native = render(core, edits, schema)
    ledger = build_ledger(core, review, src)
    errors += problems(native, schema) + check_sources(src, native, ledger)
    errors += problems(ledger, read(Path(__file__).resolve().parents[1]/"schemas/ledger.json"), "ledger")
    for item in records([ledger, native]):
        if "calculation_id" in item and item["calculation_id"] not in ledger["calculation_index"]:
            errors.append("unknown calculation_id " + str(item["calculation_id"]))
    if errors:
        return {"must_fix": list(dict.fromkeys(errors))}
    bundle = artifacts(ledger, native, src)
    if stage == "replay":
        manifest = read(out/"replay_manifest.json")
        diff = [f for f, txt in bundle.items() if (out/f).read_bytes() != txt.encode() or manifest.get(f) != hashlib.sha256(txt.encode()).hexdigest()]
        return {"replay_pass": not diff, "must_fix": diff}
    extras = [p.name for p in out.iterdir() if p.name not in set(bundle) | {"replay_manifest.json"}]
    for filename, txt in bundle.items():
        write(out/filename, txt)
    write(out/"replay_manifest.json", dump({f: hashlib.sha256(t.encode()).hexdigest() for f, t in bundle.items()}, indent=2)+"\n")
    return dict(status=core["status"], overall_verdict=core["overall_verdict"], recommended_plan_id=core["recommended_plan_id"],
                repaired=sorted(k for k in managed if k in old and old[k] != native.get(k) and k in native),
                uncertainty=len(core["uncertainty"]), warnings=src.warnings + ["extra file " + x for x in extras], must_fix=[])


def calculate(job):
    op = job["op"]
    if op == "convert":
        val = convert(job["value"], job["from"], job["to"])
        return {"value": val, "compatible": val is not None}
    if op == "power":
        return {"approx_min_per_group": power_size(job), "method": "two independent arms, normal approximation"}
    if op == "domain":
        val, error = domain(job, job["domain"])
        return dict(value=val, error=error, in_domain=not error)
    if op not in ("cost", "budget", "schedule", "samples", "revision"):
        raise ValueError("Unknown calculator " + op)
    p, c = job.get("plan", {}), job.get("contracts", {})
    if op in ("cost", "budget") and "items" in job:
        p = dict(p, cost_items=job["items"])
        c = dict(c, pricing={item["name"]: item.get("unit_price") for item in job["items"]}, budget_cap=job.get("cap"))
    meta = dict(data=p, plan_id="calculator", refs={})
    a = Review(meta, c).run()
    if op == "revision":
        revision, search = counterfactual(meta, c, {}, {}, [], a)
        return dict(revision, counterfactual=search) if revision else None
    result = a["arithmetic"]["budget" if op == "cost" else op]
    def category(code):
        if any(k in code for k in ("BUDGET", "PRICE", "COST", "QUANTITY", "PLAN_TOTAL")):
            return "cost"
        if any(k in code for k in ("ATTRITION", "POWER", "SAMPLE")):
            return "samples"
        return "schedule"
    result["issues"] = [x for x in a["blockers"]+a["missing_required_info"]
                        if x["domain"] == DOMAINS[3] and category(x["code"]) == ("cost" if op=="budget" else op)]
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    cmds = ap.add_subparsers(dest="command", required=True)
    for cmd in ("inspect", "finish", "replay", "evidence", "calculate"):
        sub = cmds.add_parser(cmd)
        if cmd in ("inspect", "replay"):
            sub.add_argument("--input", type=Path, default=Path("/input"))
        if cmd != "calculate":
            sub.add_argument("--work", type=Path, default=Path("/app/work"))
            sub.add_argument("--output", type=Path, default=Path("/app/output"))
        if cmd == "finish":
            sub.add_argument("--review", type=Path)
        if cmd == "evidence":
            for k in ("id", "query", "source", "coordinate"):
                sub.add_argument("--"+k)
            sub.add_argument("--limit", type=int, default=20)
        if cmd == "calculate":
            sub.add_argument("--batch", help="JSON array, @file or stdin")
    args = ap.parse_args()
    if args.command == "evidence":
        count = 0
        with (args.work/"evidence_index.jsonl").open(encoding="utf8") as f:
            for line in f:
                d = loads(line)
                if (not args.id or args.id == d["evidence_id"]) and (not args.query or args.query in line) and (
                        not args.source or args.source == d["source_file"]) and (not args.coordinate or args.coordinate == d["original_coordinate"]):
                    print(line.rstrip())
                    count += 1
                    if count >= args.limit:
                        break
        return 0
    if args.command == "calculate":
        raw = args.batch or sys.stdin.read()
        batch = read(Path(raw[1:])) if raw.startswith("@") else loads(raw)
        answers = []
        for job in many(batch):
            try:
                answers.append(calculate(job))
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                answers.append({"error": str(exc)})
        print(dump(answers))
        return 0
    report = audit(args)
    print(dump(report))
    return 1 if report.get("must_fix") else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, AttributeError, IndexError) as exc:
        print(dump({"must_fix": [type(exc).__name__ + " " + str(exc)]}))
        sys.exit(1)

