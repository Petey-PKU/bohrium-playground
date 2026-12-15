"""One source of truth for the native result, narrative, owner queue and replay."""
import csv
from copy import deepcopy
import io
import re

import native
from engine import dump, sha

WORKFLOW = ("pending_verification","hold_for_review","conflict_open","reconciled","blocked_missing_data")


def nodes(x):
    if isinstance(x,dict):
        yield x
        for y in x.values():
            yield from nodes(y)
    elif isinstance(x,list):
        for y in x:
            yield from nodes(y)


def citation_checks(x, evidence, sources, index):
    issues = []
    at = {(e["source_file"],e["original_coordinate"]):e for e in evidence}
    by_id = {e["evidence_id"]:e for e in evidence}
    for obj in nodes(x):
        if "calculation_id" in obj and obj["calculation_id"] not in index:
            issues.append("Unknown calculation_id "+str(obj["calculation_id"]))
        if "source_file" in obj and obj["source_file"] not in sources:
            issues.append("Missing file "+str(obj["source_file"]))
        refs = obj.get("evidence_ids",[])
        if not isinstance(refs,list):
            issues.append("Expected evidence_ids array")
            continue
        for ref in refs+[obj[k] for k in ("evidence_id","raw_evidence_id","paper_evidence_id") if k in obj]:
            if not isinstance(ref,str) or ref not in by_id:
                issues.append("Unknown evidence_id "+str(ref))
        if "raw_evidence_id" in obj and "evidence_id" in obj and obj["raw_evidence_id"]!=obj["evidence_id"]:
            issues.append("Raw evidence link disagrees with the source citation")
        if "paper_evidence_id" in obj and isinstance(obj.get("paper"),dict) and obj["paper_evidence_id"]!=obj["paper"].get("evidence_id"):
            issues.append("Paper evidence link disagrees with the manuscript citation")
        if "original_coordinate" in obj or "quote_or_value" in obj:
            key = (obj.get("source_file"),obj.get("original_coordinate"))
            e = at.get(key)
            if not e or any(k in obj and obj[k]!=e[k] for k in ("evidence_id","quote_or_value","authority")):
                issues.append("Citation mismatch "+str(key))
    return issues


def enrich(d, review, must, warnings):
    updates = review.get("findings",[])
    if isinstance(updates,dict):
        updates = [dict(v,claim_id=k) for k,v in updates.items() if isinstance(v,dict)]
    if not isinstance(updates,list):
        must.append("findings must be an array or claim map")
        return
    overrides = review.get("competing_causes",{})
    if isinstance(overrides,dict):
        updates = updates + [dict(claim_id=k,competing_causes=v) for k,v in overrides.items()]
    else:
        must.append("competing_causes must be keyed by claim_id")
    by_id = {a["claim_id"]:a for a in d["anomalies"]}
    replaced = set()
    for u in updates:
        if not isinstance(u,dict) or u.get("claim_id") not in by_id:
            must.append("Unknown claim in findings · "+str(u))
            continue
        a = by_id[u["claim_id"]]
        for k in ("insight","owner","check","if_confirmed","if_rejected","assessment"):
            if k in u:
                if not isinstance(u[k],str) or not u[k].strip():
                    must.append(a["claim_id"]+" needs nonempty "+k)
                else:
                    a[k] = u[k]
        if "status" in u:
            if u["status"] in WORKFLOW:
                a["workflow_status"] = u["status"]
            elif isinstance(u["status"],str):
                a["assessment"] = " ".join(filter(None,(a.get("assessment"),u["status"])))
            else:
                must.append(a["claim_id"]+" needs a workflow status string")
        if "causes" in u or "competing_causes" in u:
            causes = u.get("competing_causes",u.get("causes"))
            if a["claim_id"] in replaced or ("causes" in u and "competing_causes" in u):
                must.append(a["claim_id"]+" needs one replacement cause list")
            elif not isinstance(causes,list) or not causes or not all(isinstance(c,dict) and all(
                    isinstance(c.get(k),str) and c[k].strip() for k in ("hypothesis","support","counter")) for c in causes):
                must.append(a["claim_id"]+" needs hypothesis, support and counter per cause")
            elif len({" ".join(c["hypothesis"].casefold().split()) for c in causes}) != len(causes):
                must.append(a["claim_id"]+" needs distinct competing hypotheses")
            else:
                a["causes"] = deepcopy(causes)
                replaced.add(a["claim_id"])
        if "evidence_ids" in u:
            a["review_evidence"] = u["evidence_ids"]
    for k in review.keys()-{"findings","competing_causes","summary","limits","uncertainty","native","change_records","design","citations"}:
        warnings.append("Unrecognized review field "+k+" · use findings or native")


def assemble(facts,review,early=False,issues=()):
    d = deepcopy(facts)
    case,task = d.pop("case"),d.pop("task")
    must,warnings = list(issues),[]
    d["case_id"] = case.get("case_id","unknown")
    if "summary" in review and not isinstance(review["summary"],str):
        must.append("Review summary must be a string")
    enrich(d,review,must,warnings)
    d["review"] = review
    d["status"] = "partial" if early or must or d["blockers"] else "completed"
    d["uncertainty"] = list(d["blockers"])+d["limits"]+[
        "Screening candidates are not confirmed causes. Check comparable controls, independent repeats and original units before intervention."]
    for k in ("uncertainty","limits"):
        vals = review.get(k,[])
        if isinstance(vals,list) and all(isinstance(v,str) for v in vals):
            d["uncertainty"].extend(vals)
        else:
            must.append("Review "+k+" requires a list of strings")
    d["needs_human_verification"] = bool(d["blockers"] or d["anomalies"] or d["limits"])
    d["source_ambiguities"] = d["blockers"]+d["limits"]
    d["grounding_and_ambiguity_notice"] = "Raw observations govern measurement claims. Paper passages are comparators. Script intent and review judgments remain separate."
    d["change_records"] = ["Raw inputs retained. Deterministic inspection."] + ([] if early else [
        "Agent review incorporated" if review else "Automatic assembly without domain review"])
    if isinstance(review.get("change_records"),list):
        d["change_records"] += review["change_records"]
    n = len(d["anomalies"])
    executive = ("Hold inference pending missing evidence." if d["blockers"] else
                 f"Review {n} findings before relying on the affected conclusions." if n else
                 "Use descriptive estimates only. Confirm the design and replication before generalizing.")
    if not d["blockers"]:
        if d.get("reconciliation") and any(r["status"]=="conflict" for r in d["reconciliation"]):
            executive += " Hold the affected decision pending reconciliation of source records and review criteria."
        if d.get("sensitivity"):
            executive += " " + d["sensitivity"][0]["conclusion"]
        if d.get("paired_comparisons"):
            first = d["paired_comparisons"][0]
            executive += (f" {first['metric']} · {first['estimator_a']} minus {first['estimator_b']} "
                          f"= {first['mean_diff']:.6g} across {first['n_splits']} pairs. "
                          "These folds alone cannot establish general superiority.")
    d["summary"] = dict(summary=executive,review=review.get("summary",""),findings=n,
                        traces=len(d.get("traces",[])),runs=len(d.get("runs",[])),sheets=len(d.get("sheets",[])))
    design = dict(hypotheses_and_variables=case.get("hypothesis",case.get("objective",next((s.strip("# ") for s in task.splitlines() if s.strip()),"Evaluate deviations from comparable controls"))),
                  controls=case.get("controls","Compare like strata, paired folds or the linked source record. Verify exchangeability."),
                  equipment_and_materials=case.get("equipment","Trace supplied specimen, batch and export identifiers. Confirm calibration logs separately."),
                  timeline_cost=case.get("budget","Start with existing records. Cost, available instrument time and sample reserve need owner confirmation."),
                  parameter_ranges=case.get("thresholds","Use the stated exploratory rules only as review triggers. Confirm acceptance limits."),
                  risks_and_anomalies="Do not delete flagged data or release decisions automatically. PI must confirm repeat feasibility, safety, ethics and equipment availability.")
    if "equipment" not in case and any(r.get("mode")=="executed" and not r.get("sample_id_column") for r in d.get("runs",[])):
        design["equipment_and_materials"] = ("For ID-less inputs, link the original row and exact feature tuple to "
                                             "the export manifest and independent acquisition log before relabelling.")
    if isinstance(review.get("design"),dict):
        design.update(review["design"])
    d["six_elements_crossref"] = design
    d["workorder"] = dict(task=task,case={k:v for k,v in case.items() if k!="output_contract"})
    index = {}
    by_coord = {(e["source_file"],e["original_coordinate"]):e["evidence_id"] for e in d["evidence"]}
    def register(row,path,method):
        cid = f"C{len(index)+1:05d}"
        row["calculation_id"] = cid
        index[cid] = dict(pointer=path,method=method)
        ref = row.get("evidence_id")
        if ref:
            index[cid]["evidence_id"] = ref
        if "paper_evidence_id" in row:
            index[cid].update(raw_evidence_id=row["raw_evidence_id"],paper_evidence_id=row["paper_evidence_id"])
        return cid
    for kind,method in (
        ("traces","Header-selected raw peak and script comparison"),("joins","Specimen ID linkage"),
        ("matlab","Static processing audit"),("sensitivity","Recompute after flagged exclusions"),
        ("runs","Split record or executed held-out predictions"),("groups","Grouped descriptive statistics"),
        ("paired_comparisons","Paired A minus B differences and two-sided sign test"),
        ("trends","Descriptive comparison"),("reconciliation","Raw versus paper transcription"),
        ("unresolved_claims","Qualitative review required"),("anomalies","Diagnostic screen and competing explanations")):
        for i,row in enumerate(d.get(kind,[])):
            if kind=="traces":
                ref = by_coord.get((row["source_file"],"row:"+str(row["peak_row"])))
                if ref:
                    row["evidence_id"] = ref
            register(row,f"/{kind}/{i}",method)
    causes,steps,follow = [],[],[]
    for i,a in enumerate(d["anomalies"]):
        a.setdefault("owner","Data steward" if a["kind"].startswith("paper_") else "Analysis lead")
        a.setdefault("summary",f"{a['kind']} · {a.get('specimen_id','')} · {a['observed']} vs {a['baseline']}")
        for rank,c in enumerate(a["causes"],1):
            c.update(rank=rank,cause_id=f"{a['claim_id']}.{rank}",claim_id=a["claim_id"],evidence_id=a["evidence_id"])
            register(c,f"/anomalies/{i}/causes/{rank-1}","Qualitative hypothesis ordered for verification, not causal proof")
            causes.append(c)
        pointer = {k:a[k] for k in ("claim_id","calculation_id","evidence_id","owner")}
        steps.append(dict(pointer,action=a["check"],linked_cause_ids=[c["cause_id"] for c in a["causes"]]))
        follow.append(dict(pointer,if_confirmed=a["if_confirmed"],if_rejected=a["if_rejected"]))
    d.update(candidate_causes=causes,verification_steps=steps,followup_experiments=follow)
    if review:
        d["review_record"] = dict(judgment=review)
        register(d["review_record"],"/review_record","Agent interpretation, verify against evidence")
    # Keep catalogue disputes separate from observed trace anomalies.
    d["additional_checks"] = []
    def add_check(e,owner,action,yes,no,state="pending_verification"):
        if not e:
            return
        i = len(d["additional_checks"])
        check = dict(e,claim_id=f"V{i+1:03d}",owner=owner,check=action,if_confirmed=yes,if_rejected=no,workflow_status=state)
        register(check,f"/additional_checks/{i}","Qualitative verification of unresolved evidence")
        d["additional_checks"].append(check)
    for j in d.get("joins",[]):
        if j["status"] in ("matched","no_workbook"):
            continue
        refs = j["matches"][0]["evidence"] if j["matches"] else []
        origin = next((e for e in d["evidence"] if e["source_file"]==j.get("source_file")),None)
        add_check(refs[0] if refs else origin,"Register custodian",
                  "Resolve "+j["status"]+" for "+j["specimen_id"]+" using acquisition ID and signed register.",
                  "If identity is confirmed, rerun the corrected stratification.",
                  "Keep disputed fields out of comparisons until independently linked.",
                  "blocked_missing_data" if j["status"].startswith("missing") else "conflict_open")
    for r in d.get("unresolved_claims",[]):
        add_check({k:r[k] for k in ("source_file","original_coordinate","quote_or_value","evidence_id")},
                      "Manuscript reviewer","Identify population and raw column for "+r["original_coordinate"],
                      "If scope matches, recompute from the identified raw records.",
                      "Keep the claim unverified and out of the primary estimate.","blocked_missing_data")
    if not n and not d["additional_checks"] and d["evidence"]:
        raw = next((e for e in d["evidence"] if e["authority"]=="raw_measurement"),None)
        if not raw:
            add_check(d["evidence"][0],"Study lead","Obtain the raw measurements and the acquisition or split manifest.",
                      "When delivered, repeat inspection and verify coverage.","Keep the interpretation on hold.","blocked_missing_data")
        elif d.get("paired_comparisons"):
            add_check(raw,"Analysis lead","Compare held-out identities, preprocessing and scoring denominators between estimators.",
                      "If aligned, retain the paired description and seek independent validation.",
                      "If unmatched, rebuild the split manifest and recompute before ranking.")
        else:
            add_check(raw,"Analysis lead","Verify source coverage, scale and matched controls before using the reported trends.",
                      "If controls align, use descriptive estimates within the measured range.",
                      "Hold extrapolation and repeat the comparison within matched strata.")
    d["calculation_index"] = index
    for obj in nodes([d.get(k,[]) for k in ("traces","joins","matlab","anomalies")]):
        if "original_coordinate" in obj and "source_file" in obj:
            ref = by_coord.get((obj["source_file"],obj["original_coordinate"]))
            if ref:
                obj.setdefault("evidence_id",ref)
    sources = {x["source_file"] for x in d["sources"]}
    must.extend(citation_checks([review]+[d.get(k,[]) for k in ("anomalies","traces","joins","matlab","reconciliation")],
                                d["evidence"],sources,index))
    d["verification"] = dict(must_fix=must,scientific_uncertainty=d["uncertainty"],warnings=warnings)
    contract = case.get("output_contract",case.get("output_schema",{}))
    custom = review.get("native",{})
    if not isinstance(custom,dict):
        must.append("native must be an object")
        custom = {}
    core = {k:v for k,v in d.items() if k not in ("evidence","review","calculation_index","review_record","workorder")}
    custom = custom.copy()
    for k in list(custom):
        try:
            bound = native.translated(k,core)
        except KeyError:
            continue
        if custom.pop(k)!=bound:
            must.append("Protected computed field · "+k)
    try:
        spec = native.schema(contract)
        # Keep intermediate working in the ledger, unless explicitly requested.
        declared = set(spec.get("properties",{})) if isinstance(spec,dict) else set()
        if isinstance(spec,dict) and any(k in spec for k in ("$ref","allOf","anyOf","oneOf","if")):
            declared.update(d)
        for k in ("evidence","calculation_index"):
            if k in declared:
                core[k] = d[k]
        for k in ("traces","trends","sheets"):
            if k in core and k not in declared:
                working = {"evidence","formula_audit","operands","coordinates","header_rows","physical_rows",
                           "formulas","preamble"}
                core[k] = [{name:v for name,v in row.items() if name not in working} for row in core[k]]
        if "joins" in core and "joins" not in declared:
            core["joins"] = [{k:v for k,v in r.items() if k!="matches" or r["status"]!="matched"} for r in core["joins"]]
        if "runs" in core and not any("neighbor_geometry" in obj for obj in nodes(spec)):
            core["runs"] = [{k:v for k,v in r.items() if k!="neighbor_geometry"} for r in core["runs"]]
        def render():
            core["status"] = "partial" if must else d["status"]
            return native.project(dict(custom,**core),spec)
        result = render()
        diagnostics = native.errors(result,spec)
        must.extend(diagnostics)
        if must:
            d["status"] = "partial"
            result = render()
    except (KeyError,TypeError,ValueError,ArithmeticError,RecursionError,re.error,IndexError) as exc:
        must.append("Native schema · "+str(exc))
        d["status"] = "partial"
        result = dict(core,status="partial")
    must[:] = sorted(set(must))
    warnings.sort()
    return result,d


def display(v):
    if isinstance(v,(list,dict)):
        return dump(v,False)
    if isinstance(v,float):
        return f"{v:.10g}"
    return "—" if v is None else str(v)


def report(d):
    lines = ["# Experimental attribution · "+str(d["case_id"]),
             f"**{d['status'].upper()}** · {d['summary']['summary']}",d["summary"]["review"],
             d["grounding_and_ambiguity_notice"],"## 1 · Question and controls"]
    for k,v in d["six_elements_crossref"].items():
        lines.append("- **"+k.replace("_"," ").capitalize()+"** · "+display(v))
    lines += ["## 2 · Measurements and trends"]
    for t in d["trends"]:
        lines.append("- "+t["calculation_id"]+" · "+t["summary"])
    def grid(title,rows,keys):
        if not rows:
            return
        lines.append("### "+title)
        keys = [k for k in keys.split() if any(k in r for r in rows)]
        lines.append("| "+" | ".join(k.replace("_"," ") for k in keys)+" |\n|"+"---|"*len(keys)+"\n"+
                     "\n".join("| "+" | ".join(display(r.get(k)).replace("|",r"\|").replace("\n"," ") for k in keys)+" |" for r in rows))
    grid("Raw peaks · joint exclusion",d.get("sensitivity"),"group unit with_n without_n with_mean without_mean excluded calculation_id")
    singles = [dict(s,group=r["group"],reference_group=r.get("reference_group"),unit=r["unit"],
                    calculation_id=r["calculation_id"]) for r in d.get("sensitivity",[]) for s in r.get("individual_exclusions",[])]
    grid("Raw peaks · exclude one specimen at a time",singles,
         "specimen_id excluded_group group reference_group unit group_mean reference_mean difference ordering calculation_id")
    for m in d.get("matlab",[]):
        grid("Processing · "+m["source_file"]+" · "+m["calculation_id"],m["formulas"],"line name expression roles")
    if d.get("traces"):
        matches = sum(t["formula_check"]=="match" for t in d["traces"])
        lines.append(f"Workbook and processing agreement verified for {matches}/{len(d['traces'])} traces. The ledger identifies each peak row, join and comparison.")
        grid("Trace exceptions",[t for t in d["traces"] if t["flags"] or t["join_status"]!="matched"],
             "specimen_id source_file group join_status peak peak_row unit flags formula_check calculation_id")
        anchors = [dict(t["evidence"][key],specimen_id=t["specimen_id"],position=label)
                   for t in d["traces"] if "upper_plateau" in t["flags"]
                   for key,label in (("pre_onset","before"),("peak","onset"),("last_peak","last tie"),("post_offset","after"))
                   if key in t["evidence"]]
        grid("Tied peak · raw rows",anchors,"specimen_id position original_coordinate quote_or_value evidence_id")
        for join in d.get("joins",[]):
            if join["status"] in ("ambiguous","conflict"):
                refs = ", ".join(m["source_file"]+" "+(m["sheet"] or "row")+" "+str(m["row"]) for m in join["matches"])
                lines.append(f"{join['specimen_id']} · {refs}. {', '.join(join['reasons'])}. Resolve against the signed register before using disputed fields.")
    if d.get("runs") and d["runs"][0]["mode"]=="executed":
        r = d["runs"][0]
        models = {x["estimator"]:x["parameters"] for x in d["runs"]}
        lines.append(f"Executed on {r['source_file']} · {', '.join(r['features'])} → {r['target']}. "
                     f"First seed {r['seed']}. Full split membership, preprocessing and confusion matrices are indexed in the ledger.")
        for model,settings in models.items():
            lines.append(f"- **{model}** · {display(settings)}")
        if any(r.get("neighbor_geometry") for r in d["runs"]):
            lines.append("For each held-out row, runs[].neighbor_geometry in the ledger lists squared distances "
                         "for the voting neighbors and the first excluded neighbor when available.")
    grid("Fold results",d.get("runs"),"split estimator n_train n_test errors error_rows metrics calculation_id")
    grid("Paired A − B",d.get("paired_comparisons"),"estimator_a estimator_b metric direction n_splits mean_diff sd_diff t_stat p_value wins_a wins_b ties note calculation_id")
    for pair in d.get("paired_comparisons",[]):
        lines.append(pair["dependence"])
        grid("Leave one split out · "+pair["metric"],pair.get("leave_one_out"),"excluded_split n_splits mean_diff wins_a wins_b ties")
    if d.get("reconciliation"):
        rows = [dict(r,passage=r["paper"]["source_file"]+" "+r["paper"]["original_coordinate"]) for r in d["reconciliation"]]
        grid("Raw observations govern · paper claims compared separately",rows,
             "source_file original_coordinate raw_evidence_id observed raw_unit passage paper_evidence_id claimed paper_unit kind status reason calculation_id")
    grid("Unbound paper passages",d.get("unresolved_claims"),"source_file original_coordinate quote_or_value calculation_id")
    lines.append("## 3 · Anomaly magnitude and threshold provenance")
    if not d["anomalies"]:
        lines.append("No candidate is listed. Check input coverage and limitations before interpreting this result.")
    grid("Triage",d["anomalies"],"claim_id specimen_id estimator split metric kind group source_file original_coordinate observed baseline deviation threshold evidence_id calculation_id")
    lines += ["## 4 · Competing explanations","Ranked for checking. Associations and screen flags do not establish causation."]
    for a in d["anomalies"]:
        lines.append(f"### {a['claim_id']} · {a['summary']}\n\n{a.get('insight','')} {a.get('assessment','')}")
        for i,c in enumerate(a["causes"],1):
            lines.append(f"{i}. **{c['hypothesis']}** ({c['calculation_id']})  \n   Support · {c['support']}  \n   Counterevidence or unresolved alternative · {c['counter']}")
    lines.append("## 5 · Lowest-cost checks")
    grid("Assigned review",d["anomalies"]+d["additional_checks"],"claim_id owner check evidence_id calculation_id")
    lines.append("## 6 · Decisions and follow-up")
    grid("Decision branches",d["anomalies"]+d["additional_checks"],"claim_id if_confirmed if_rejected")
    lines.append("## Limitations and release conditions")
    lines.extend("- "+x for x in d["verification"]["must_fix"]+d["uncertainty"])
    lines.append("Review the indexed working in calculation_ledger.json. Use the original inputs and installed scripts/audit.py replay --input input --output output to verify the bundle. Expect replay_pass=true for an unchanged, structurally sound delivery.")
    return "\n\n".join(str(line).strip() for line in lines if str(line).strip())+"\n"


def checklist(d):
    target = io.StringIO()
    writer = csv.writer(target,lineterminator="\n")
    writer.writerow("claim_id,owner,calculation_id,evidence_id,status,next_action,if_confirmed,if_rejected,source_file,coordinate,finding,insight,review,limits".split(","))
    for a in d["anomalies"]+d["additional_checks"]:
        state = a.get("workflow_status")
        if state not in WORKFLOW:
            state = ("conflict_open" if "paper" in a else "blocked_missing_data" if d["blockers"] else
                     "hold_for_review" if a.get("kind") in ("upper_plateau","flatline","load_limit","above_review_limit","below_review_limit") else
                     "pending_verification")
        finding = " ".join(filter(None,(a.get("summary",str(a["quote_or_value"])),a.get("assessment"))))
        writer.writerow([a["claim_id"],a["owner"],a["calculation_id"],a["evidence_id"],state,
                         a["check"],a["if_confirmed"],a["if_rejected"],a["source_file"],a["original_coordinate"],
                         finding,a.get("insight",""),d["summary"]["review"],display(d["review"].get("limits",[]))])
    return target.getvalue()


def bundle(facts,review,issues=()):
    result,d = assemble(facts,review,issues=issues)
    files = {"result.json":dump(result)+"\n","calculation_ledger.json":dump(d)+"\n",
             "anomaly_report.md":report(d),"attribution_checklist.csv":checklist(d)}
    manifest = dict(case_id=d["case_id"],inputs={s["source_file"]:s["sha256"] for s in d["sources"]},
                    sha256={k:sha(v.encode()) for k,v in files.items()},review=review,
                    replay="python3 scripts/audit.py replay --input input --output output")
    files["replay_manifest.json"] = dump(manifest)+"\n"
    return files,dict(status=d["status"],**d["verification"])
