"""Single source for the numerical ledger, release report and owner checklist."""
import csv
import io
from inputs import dump, many


def build_ledger(core, review, src):
    index, constraints, conflicts = {}, [], []
    sections = {2: ["resources"], 3: ["budget", "schedule", "samples"], 4: ["parameters"], 6: ["compliance"]}
    for i, a in enumerate(core["plan_audits"]):
        base = f"/plan_audits/{i}"
        index[a["calculation_id"]] = dict(kind="arithmetic", pointer=base+"/arithmetic", version_key=a["version_key"])
        for j, d in enumerate(a["domain_checks"]):
            work = [base+"/arithmetic/"+x for x in sections.get(j, [])]
            index[d["calculation_id"]] = dict(kind="arithmetic" if 2 <= j <= 4 else "qualitative",
                pointer=f"{base}/domain_checks/{j}", domain=d["domain"], working=work, version_key=a["version_key"])
    for path, ids in src.refs.items():
        claim = "contract/"+"/".join(map(str, path))
        for eid in ids:
            cid = f"K{len(constraints)+1}"
            index[cid] = dict(kind="contract", pointer=f"/contract_evidence/{len(constraints)}")
            constraints.append(dict(src.index[eid], calculation_id=cid, claim_id=claim, conclusion="planning constraint"))
    for x in src.conflicts:
        paper = "ignored_reason" in x
        pair = dict(field=x["field"])
        for key, eid in zip(("kept", "ignored"), (x["evidence_ids"][0], x["evidence_ids"][-1])):
            e = src.index[eid]
            row = dict(authority="organizer_contract", evidence_id=eid, source_file=e["source_file"],
                       coordinate=e["original_coordinate"], value=x[key], original_coordinate=e["original_coordinate"],
                       quote_or_value=e["quote_or_value"])
            if key == "ignored":
                row.update(authority="paper_reference_only" if paper else "competing_contract",
                           reason=x.get("ignored_reason") or x["reason"])
            pair[key] = row
        conflicts.append(pair)
    return dict(core, calculation_index=index, contracts=src.facts, review=review,
                conflict_evidence=conflicts, contract_evidence=constraints)


def show(value):
    if value is None:
        return "—"
    if isinstance(value, dict):
        if "value" in value and "unit" in value:
            return f'{value["value"]} {value["unit"]}'
        return ", ".join(f"{k} = {show(v)}" for k, v in value.items())
    if isinstance(value, list):
        return " · ".join(map(show, value)) or "—"
    return str(value)


def row(*values):
    return "| " + " | ".join(show(v).replace("|", "\\|").replace("\n", " ") for v in values) + " |"


def table(*heads):
    return [row(*heads), row(*(["---"] * len(heads)))]


def label(a):
    return f'{a["plan_id"]} (rev {a["version"]})' if a["version"] != a["plan_id"] else a["plan_id"]


def repair(a):
    r = a["revision"]
    if not r:
        return "No hard failure" if a["verdict"] != "insufficient_information" else "Evidence incomplete"
    if r["status"] == "no_verified_revision":
        return "None verified · " + show([b["code"] for b in r["remaining_gaps"]])
    if r["status"] == "candidate_feasible_revision":
        return "Candidate only · " + show(r["changes"])
    return ("Unique · " if a["counterfactual"]["unique_minimum"] else "Tied · ") + show(r["changes"])


def search_table(plans):
    lines = ["", "## Counterfactual trials", "",
             "Counts include the original. Equivalent quantities count once. Passing means no hard blocker. "
             "Verified minima also require resolved calculation gaps and exhaustive search. Minimize changed paths, then cost. "
             "Lexical edit order picks a representative among ties, without implying scientific preference.", "",
             *table("Version", "Raw tested / pass", "Distinct states tested", "Passing states", "Minimum or residual", "Cost / h / samples")]
    for a in plans:
        s, r = a["counterfactual"], a["revision"]
        chosen = r or a
        tied = s["tied_optimal_alternatives"]
        result = repair(a)
        if r and r["status"] == "no_verified_revision" and r["changes"]:
            result = show(r["changes"]) + " leaves " + show([b["code"] for b in r["remaining_gaps"]])
        if tied:
            result = "Tied minima · " + show([t["trial_id"] + " " + show(t["changes"]) for t in tied])
        if not s["exhaustive"]:
            result += f' (incomplete search, {s["invalid_options"]} invalid options among {s["combinations"]} combinations)'
        lines.append(row(label(a), f'{s["raw_combinations_tested"]} / {s["raw_passing_count"]}', s["distinct_states_tested"],
                         s["passing_states_count"], result, " / ".join(show(chosen[k]) for k in ("total_cost","elapsed_hours","required_samples"))))
    lines += ["", "Each version’s `counterfactual.trials` in the ledger gives the complete distinct trial table. "
              "The technical result leaves authorization with the PI and the relevant review owners."]
    return lines


def calendar(plans):
    rows = []
    for a in plans:
        slots = a["arithmetic"]["schedule"]["calendar"]
        for title, item in [("original", a), ("edit", a["revision"])]:
            if not item or title == "edit" and (item["remaining_gaps"] or item["arithmetic"]["schedule"]["calendar"] == slots):
                continue
            for s in item["arithmetic"]["schedule"]["calendar"]:
                note = f'Overrun {s["overrun_hours"]} h' if s["overrun_hours"] else f'{s["post_hours"]} h after slot'
                rows.append(row(label(a)+" "+title, s["resource"], s["prep_hours"], s["latest_prep_start"],
                                s["booking_start"], s["booking_end"], s["earliest_post_booking_finish"], note))
    if not rows:
        return []
    return ["", "## Fixed booking calendar", "",
            "Z denotes UTC. Bounds assume the stated slot and dependency path. Overruns are hypothetical. Check conflicts separately.", "",
            *table("Version", "Resource", "Prep h", "Latest prep start", "Ready / start", "Slot end", "Earliest post-booking finish", "Timing"), *rows]


def sample_rule(s):
    if "factors" not in s:
        return "verify missing inputs"
    groups, cond, n, times, amount, loss = s["factors"]
    if s["method"] == "retention":
        return f'{groups} groups × {cond} conditions × ceil({n} / (1 − {loss})) × {times} × {amount} = {s["required_with_attrition"]}'
    rounding = "rounded up to " if s["required_base"] * (1+loss) != s["required_with_attrition"] else "= "
    return f'{s["required_base"]} × (1 + {loss}) {rounding}{s["required_with_attrition"]}'


def checklist(lines, ledger, src):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow("version_key plan_id verdict domain owner status finding action claim_id calculation_id evidence_ids "
                    "sources hard_blockers plan_notes conditions uncertainty limits sign_off".split())
    lines.extend(["", "## Domain audit", "", "Advisory scientific and QC actions remain review conditions unless listed as mandatory blockers."])
    for a in ledger["plan_audits"]:
        m = a["arithmetic"]
        charges = [f'{item["item"]} {show(item["quantity"])} × {show(item["unit_price"])}' for item in m["budget"]["lines"]]
        lines.extend(["", "### " + label(a), "", "Charges · " + show(charges) + ". " +
                      "Sample rule · " + sample_rule(m["samples"]) + "."])
        lines.extend("- " + show(note) for note in a["plan_notes"])
        lines.extend(["", *table("Domain", "Owner", "Status", "Finding", "Action", "calculation_id")])
        follow = [x for x in a["conditions"] if x not in [d["action"] for d in a["domain_checks"]]]
        context = [show(a["plan_notes"]), show(follow), show(ledger["unresolved"]+a["uncertainty"]), show(a["limits"])]
        for d in a["domain_checks"]:
            refs = [src.index[eid]["source_file"]+"#"+src.index[eid]["original_coordinate"] for eid in d["evidence_ids"]]
            hard = [b["code"] for b in a["blockers"] if b["domain"] == d["domain"]]
            finding = d["summary"]
            if d["status"] == "unverified" and finding == d["action"]:
                finding = show(d["proposed"]) if d["proposed"] else "Supporting evidence required"
            if hard and not all(code in finding for code in hard):
                finding = show(hard) + " · " + finding
            writer.writerow([a["version_key"], a["plan_id"], a["verdict"], d["domain"], d["owner"], d["status"], finding,
                             d["action"], d["claim_id"], d["calculation_id"], " ".join(d["evidence_ids"]), " ".join(refs),
                             show(hard), *(context if d["domain"] == "ethics_and_safety" else [""]*4), ""])
            lines.append(row(d["domain"], d["owner"], d["status"], finding, d["action"], d["calculation_id"]))
        if follow:
            lines.extend(["", "**Release conditions**", *["- " + show(x) for x in follow]])
    return buf.getvalue()


def artifacts(ledger, native, src):
    plans = ledger["plan_audits"]
    lines = [f'# Feasibility review · {ledger["case_id"]}', "",
             f'**{ledger["overall_verdict"]}** · Recommended original **{ledger["recommended_plan_id"] or "none"}** · Audit {ledger["status"]}',
             "", f'Policy `{ledger["recommendation_policy"]}` · {ledger["selection_rule"]}', ""]
    if ledger["review"].get("executive_summary"):
        lines += [ledger["review"]["executive_summary"], ""]
    lines += ["Values show demand / limit. Capacity compares required and proposed hours before collision checks.", ""]
    lines += table("Version", "Verdict", "Cost", "Elapsed", "Samples", "Capacity", "Hard Blockers", "Verified Minimal Revision")
    blockers = []
    for a in plans:
        b, t, s = (a["arithmetic"][k] for k in ("budget", "schedule", "samples"))
        cap = [f'{n} {show(v["required_hours"])} / {show(v["capacity_hours"])} h' for n,v in a["capacity"].items()]
        lines.append(row(label(a), a["verdict"], f'{show(a["total_cost"])} / {show(b["cap"])} {b["currency"] or ""}',
                         f'{show(a["elapsed_hours"])} / {show(t["deadline_hours"])} h',
                         f'{show(a["required_samples"])} / {show(s.get("available_in_req_unit"))} {s.get("unit","")}',
                         cap, a["blocker_codes"], repair(a)))
        for x in a["blockers"]:
            blockers.append(f'- **{label(a)}** · `{x["code"]}` {x["detail"]}')
    lines += ["", "## Mandatory contract blockers", "", *(blockers or ["No established hard violation. Check unresolved evidence before release."])]
    lines += calendar(plans) + search_table(plans)
    if ledger["conflict_evidence"]:
        lines += ["", "## Source authority", "", *table("Field", "Kept", "Ignored", "Reason")]
        for pair in ledger["conflict_evidence"]:
            def cite(e):
                return f'{show(e["value"])} · {e["source_file"]}#{e["coordinate"]}'
            lines.append(row(pair["field"], cite(pair["kept"]), cite(pair["ignored"]), pair["ignored"]["reason"]))
    csv_text = checklist(lines, ledger, src)
    lines += ["", "## Limits, unresolved evidence and approval scope", ""]
    lines.extend("- " + show(x) for x in ledger["limits"]+ledger["unresolved"]+ledger["warnings"])
    for a in plans:
        if a["uncertainty"]:
            lines.append(f'- **{label(a)}** · ' + show(a["uncertainty"]))
    lines += ["", "## Version transitions and release sign-off", ""]
    for earlier, later, t in zip(plans, plans[1:], ledger["version_comparison"]["transitions"]):
        lines.append(f'- {label(earlier)} → {label(later)} · {t["version_transition"]} · '
                     f'Cleared {show(t["resolved"])} · New {show(t["introduced"])} · Persisting {show(t["persisted"])}')
    lines.extend("- " + show(t) for t in many(ledger["review"].get("change_records")))
    lines += ["", "- [ ] Manager · record the exact version and rerun all changed constraints. Hold any unresolved blocker.",
              "- [ ] Domain owners · close the checklist with evidence, date and signature. Verify QC and restart criteria.",
              "- [ ] PI and compliance lead · document scope, any amendment and authorization before starting.", "",
              "Follow each calculation_id through `calculation_ledger.json` → `calculation_index` to the finding, arithmetic and source coordinates."]
    return {"result.json": dump(native, indent=2)+"\n", "calculation_ledger.json": dump(ledger, indent=2)+"\n",
            "feasibility_report.md": "\n".join(lines)+"\n", "feasibility_checklist.csv": csv_text}
