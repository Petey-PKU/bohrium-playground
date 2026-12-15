"""Workbook screens and coordinate- or identity-bound paper comparisons."""
from collections import defaultdict
import math
import re
from statistics import median
from materials import cite, col, json_leaves, numeric

UNIT = re.compile(r"(?<!\w)(?:[µμunmk]?g\s*/\s*[µμum]?l|[µμunm]?mol\s*/\s*l|mg|ppm|ppb|mAU|mV|nm|%|k?N|MPa)(?!\w)", re.I)
METHOD = re.compile(r"\b(?:RP-HPLC|HPLC(?:-UV)?|LC-MS(?:/MS)?|UPLC|UV(?:-Vis)?|GC-MS|spectrophotometry|ELISA)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?!\w)")
CELL = re.compile(r"(?:'([^']+)'|([\w.-]+))!\$?([A-Za-z]{1,3})\$?(\d+)")
SAMPLE = re.compile(r"(?:\bn\s*[:=]|\bsample[_ ]?count\b|样本量|\b\d+\s+samples\b)", re.I)
THRESHOLD = re.compile(r"threshold|cut[- ]?off|acceptance|limit|review[ _-]?trigger|阈值|限值",re.I)
IDENTITY = re.compile(r"^(?:sample|specimen|vial|accession|code|id)(?:\b|[_-]?id\b)|编号",re.I)
ID = re.compile(r"sample|specimen|vial|accession|^id$|^code|batch|lot|replicate|index|编号|批次|^time|^day|^dose|^level",re.I)
CONTROL = re.compile(r"calibr|standard|^QC|质控|校准",re.I)


def average(vals):
    return math.fsum(vals)/len(vals) if vals else None


def fmt(x):
    return f"{x:.7g}" if x is not None else "undefined"


def normal(s):
    return re.sub(r"[\s_()]+","",str(s).casefold().replace("μ","u"))


def trend(xs, ys):
    xm, ym = average(xs), average(ys)
    xx = math.fsum((x-xm)**2 for x in xs)
    yy = math.fsum((y-ym)**2 for y in ys)
    xy = math.fsum((x-xm)*(y-ym) for x,y in zip(xs,ys))
    if not xx:
        return {"slope":None,"intercept":None,"r2":None}
    return dict(slope=xy/xx,intercept=ym-xy/xx*xm,r2=xy*xy/(xx*yy) if yy else None)


def identity_column(t):
    return next((i for i,h in enumerate(t["headers"]) if IDENTITY.search(h) and not SAMPLE.search(h)),None)


def cause(hypothesis,support,counter):
    return dict(hypothesis=hypothesis,support=support,counter=counter)


def reading_diagnosis(subject,field,addr,y,med,chromatography):
    if chromatography and re.search(r"concentration|浓度",field,re.I):
        ratio = f"{y/med:.4g} times the median" if med else f"{y-med:+g} from the median"
        first = cause("Incorrect dilution factor",f"{subject} is {ratio}. A factor error scales one preparation.",
                      "Agreement of the dilution worksheet and recorded preparation volumes would weaken this explanation.")
        second = cause("Integration window error",f"Peak boundaries can change the area used to derive the concentration at {addr}.",
                       "A stable result under independent integration of the original trace would argue against a boundary error.")
        check = f"Recompute {subject} from the preparation volumes and dilution factor. Compare with {addr} and inspect the archived integration."
        yes = "If the factor is wrong, correct a versioned copy, recalculate all affected results and rescreen."
        no = "If preparation agrees, review peak boundaries, preceding injections and blanks before requesting a repeat."
    else:
        first = cause("Export row misalignment",f"A shifted {field} column could attach another reading to {subject}.",
                      "Matching keys and values in the native export would rule out a row shift.")
        second = cause("Acquisition gain change",f"A scale change before export could move {field} by {y-med:+g} relative to peers.",
                       "Stable gain settings and reference readings bracketing this record would weaken a gain explanation.")
        check = f"Match {subject} to the native {field} export by acquisition key and compare with {addr}."
        yes = "If rows shifted, repair the join on a copy and recompute affected summaries."
        no = "If the join agrees, check gain history and adjacent reference readings before requesting a repeat."
    return dict(causes=[first,second],check=check,if_confirmed=yes,if_rejected=no)


def screen(t, result, settings, by_kind, workorder):
    h = t["headers"]
    ident = identity_column(t)
    candidates = [x for x in by_kind["threshold"] if x[0]["source_file"]==t["source_file"]]
    chromatography = any(x[0]["source_file"]==t["source_file"] and re.search("HPLC|UPLC|[LG]C-MS",x[3],re.I)
                         for x in by_kind["method"]) and not CONTROL.search(t["sheet"])
    axes = [i for i,k in enumerate(h) if re.search(r"^time|^day|^dose|^level|^standard|^nominal|时间|^concentration",k,re.I)]
    if re.search("calibr|standard|校准",t["sheet"],re.I):
        axes.sort(key=lambda i:not re.search("concentration|浓度",h[i],re.I))
    strat = [i for i,k in enumerate(h) if re.match(r"batch|lot|group|treatment|批次|分组",k,re.I)]
    groups = defaultdict(list)
    for i,r in t["rows"]:
        groups[" / ".join(r[j] for j in strat) or "all rows"].append((i,r))
    for g,rows in groups.items():
        for j,field in enumerate(h):
            if ID.search(field) or j in strat or re.search("method|parameter|setting",h[0],re.I):
                continue
            points = [(i,r,numeric(r[j])) for i,r in rows if numeric(r[j]) is not None]
            if not points:
                continue
            vals = [p[2] for p in points]
            evs = [cite(t,i,j,r[j]) for i,r,y in points]
            axis = next((a for a in axes if a!=j and all(numeric(r[a]) is not None for _,r,y in points)),None)
            if axis is not None:
                xs, axis_name = [numeric(r[axis]) for _,r,y in points], h[axis]
            else:
                xs, axis_name = [i for i,r,y in points], "physical row (order only)"
            med = median(vals)
            mad = median(abs(v-med) for v in vals)
            fit = trend(xs,vals)
            label = (t["sheet"] or t["source_file"])+" · "+field+" · "+g
            n = len(vals)
            flags = []
            key = field if field in settings else t["sheet"]+"!"+col(j)
            rule = settings.get(key,{})
            if not isinstance(rule,dict):
                rule = {}
            limits = {k:numeric(rule.get(k)) for k in ("min","max")}
            refs = list(workorder.get(key,[]))
            check_limit = ""
            if rule and len(candidates)==1:
                source,num,k,limit,record = candidates[0]
                cells = [cite(source,num,q,v) for q,v in enumerate(record) if v.strip()]
                result["evidence"].extend(cells)
                refs.extend(cells)
                addr = cite(source,num,k,limit)["original_coordinate"]
                unit = UNIT.search(field)
                units = [v for v in record if UNIT.fullmatch(v.strip())]
                check_limit = f" Check scope against {addr} = {' '.join([limit]+units)}."
                if numeric(limit) not in [x for x in limits.values() if x is not None] or (
                        unit and units and normal(unit[0])!=normal(units[0])):
                    result["limits"].append(f"{label} · verify the workorder against {addr} before applying it. Value or units differ.")
            flagged = []
            for (i,r,y),e in zip(points,evs):
                over = limits["max"] is not None and y>limits["max"]
                under = limits["min"] is not None and y<limits["min"]
                if over or under:
                    kind = "above_review_limit" if over else "below_review_limit"
                    bound = limits["max" if over else "min"]
                    reason = f"{kind.replace('_',' ')} {bound:g} per case.json thresholds ({key})."+check_limit
                elif n>=5 and mad and abs(y-med) > 3.5*mad/0.67448975:
                    reason = f"Exploratory |0.67448975 × (x − median) / MAD| > 3.5, MAD={mad:g}, n={n}"
                    kind = "robust_outlier"
                elif n>=5 and not mad and y!=med and vals.count(med) >= n-1:
                    reason = f"Exploratory unique departure from {n-1} identical peers, MAD=0. Verify resolution."
                    kind = "discordant_repeat"
                else:
                    continue
                flags.append(e["original_coordinate"])
                flagged.append(i)
                links = {}
                subject = f"row {i}"
                if ident is not None and r[ident].strip():
                    subject = r[ident]
                    links["identity_evidence"] = cite(t,i,ident,subject)
                    result["evidence"].append(links["identity_evidence"])
                if over or under:
                    links["threshold_evidence"] = refs
                result["anomalies"].append(dict(e,**links,kind=kind,observed=y,baseline=med,deviation=y-med,
                    threshold=reason,group=g,column=field,specimen_id=subject,physical_row=i,
                    summary=f"{label} · {subject} = {y:g} vs group median {med:g}",
                    **reading_diagnosis(subject,field,e["original_coordinate"],y,med,chromatography)))
            kept = [(x,y) for x,(i,r,y) in zip(xs,points) if i not in flagged]
            clean = trend(*zip(*kept)) if kept else {}
            direction = "undefined" if fit["slope"] is None else ("flat" if not fit["slope"] else "increasing" if fit["slope"]>0 else "decreasing")
            summary = f"{label} · n={n}, median {med:g}, range {min(vals):g}–{max(vals):g}."
            if axis is not None:
                summary += f" OLS {direction} against {axis_name} ({xs[0]} → {xs[-1]}), slope {fmt(fit['slope'])}, R² {fmt(fit['r2'])}."
            endpoint = evs[-1]["original_coordinate"]
            summary += f" Mean {average(vals):.8g}. Last record {endpoint} = {vals[-1]:g}."
            if not flags:
                summary += " No observations removed. The comparison mean is unchanged."
            if flags:
                summary += f" Excluding {', '.join(flags)} gives mean {fmt(average([v for x,v in kept]))}."
                if axis is not None:
                    summary += f" Revised slope {fmt(clean.get('slope'))}."
            if n<5:
                summary += " Fewer than five observations. No robust outlier call."
            result["trends"].append(dict(summary=summary,group=g,column=field,source_file=t["source_file"],
                sheet=t["sheet"],n=n,mean=average(vals),median=med,mad=mad,axis=axis_name,fit=fit,
                without_flagged_mean=average([v for x,v in kept]),without_flagged_fit=clean,excluded=flags,coordinates=[e["original_coordinate"] for e in evs],
                operands=list(zip(xs,vals))))
            if len(rows)>n:
                result["limits"].append(f"{label} has {len(rows)-n} missing or nonnumeric value(s).")
            if not UNIT.search(field):
                result["limits"].append(f"{label} has no recognized measurement unit. Verify the method sheet.")


def cells(t):
    for row,r in t["header_rows"]+t["rows"]:
        for j,v in enumerate(r):
            if v.strip():
                yield row,j,v,r


def contextual(by_sample, text):
    """Require a sample token and a measurement cue, never a free-floating number."""
    found = []
    for token in dict.fromkeys(re.findall(r"[\w]+(?:[.-][\w]+)*",text.casefold())):
        for t,i,r in by_sample.get(token,()):
            h = t["headers"]
            ident = identity_column(t)
            nums = [j for j,v in enumerate(r) if j!=ident and numeric(v) is not None]
            matches = [j for j in nums if re.split(r"[\s([]",h[j])[0].casefold() in text.casefold()]
            if not matches and UNIT.search(text):
                matches = [j for j in nums if UNIT.search(h[j])]
            if len(matches)==1:
                j = matches[0]
                found.append((t,i,j,r[j],r))
    named = [v for v in found if v[0]["sheet"] and v[0]["sheet"].casefold() in text.casefold()]
    return named or found


def classify(text, raw):
    if METHOD.search(raw) or (METHOD.search(text) and numeric(raw) is None and not UNIT.fullmatch(raw)):
        return "method"
    if UNIT.fullmatch(raw.strip()):
        return "unit"
    if SAMPLE.search(text):
        return "sample_count"
    if THRESHOLD.search(text):
        return "threshold"
    return "value"


def parse_claim(text,kind):
    if kind in ("method","unit"):
        m = (METHOD if kind=="method" else UNIT).search(text)
        return m[0] if m else None
    nums = NUMBER.findall(text)
    if len(nums)==1:
        return numeric(nums[0])
    if kind=="sample_count":
        m = re.search(r"\bn\s*[:=]\s*(\d+)",text,re.I)
        if m:
            return int(m[1])
    return None


def aggregate(tables,text):
    """Aggregate claims require one named sheet and a unique measurement field."""
    count = SAMPLE.search(text)
    if not (count or re.search(r"(?i)\b(?:mean|average)\b|均值|平均",text)):
        return None
    candidates = [t for t in tables if t["sheet"] and t["sheet"].casefold() in text.casefold()]
    if len(candidates)!=1:
        return None
    t, = candidates
    columns = [j for j,h in enumerate(t["headers"]) if not ID.search(h)
               and any(numeric(r[j]) is not None for _,r in t["rows"])]
    named = [j for j in columns if t["headers"][j].split()[0].casefold() in text.casefold()]
    if len(named or columns)!=1:
        return None
    j, = named or columns
    rows = [(i,r) for i,r in t["rows"] if numeric(r[j]) is not None]
    i,row = rows[0]
    working = dict(operation="nonmissing row count" if count else "arithmetic mean",physical_rows=[n for n,r in rows],
                   coordinates=[cite(t,n,j,r[j])["original_coordinate"] for n,r in rows],
                   value=len(rows) if count else average([numeric(r[j]) for _,r in rows]))
    return (t,i,j,row[j],row),working


def population(t, working, populations):
    """Count actual rows. A settings sheet can only point to an unambiguous sample table."""
    if working:
        keep = set(working["physical_rows"])
    else:
        tables = populations.get(t["source_file"],[])
        if len(tables)!=1:
            return [],"Population scope unresolved. Verify the accession list."
        t, = tables
        keep = None
    ident = identity_column(t)
    if ident is None:
        return [],"No sample ID column identified. Verify record uniqueness."
    rows = [(i,r[ident]) for i,r in t["rows"] if keep is None or i in keep]
    refs = [cite(t,i,ident,v) for i,v in rows if v.strip()]
    distinct = len({v.strip() for i,v in rows if v.strip()})
    note = f"{t['sheet'] or t['source_file']} has {distinct} distinct IDs across {len(rows)} included rows."
    if distinct and distinct==len(rows):
        note += " Each ID is reported once in these rows. Acquisition frequency is unverified."
    else:
        note += " Check missing or repeated identifiers before counting samples."
    return refs,note


def paper_diagnosis(rec,comparable):
    """Each check tests the first mechanism against a distinct source of error."""
    kind,obs,claimed = rec["kind"],rec["observed"],rec["claimed"]
    if kind=="method":
        if (re.search("HPLC|UPLC",str(obs),re.I) and re.search("UV",str(claimed),re.I)):
            first = cause("Detector used as method shorthand","UV can describe a detector attached to a chromatograph.",
                          "A run configuration without UV detection would rule out this reading.")
        else:
            first = cause("Method name copied from a template","The method label can be edited separately from the acquisition settings.",
                          "A label imported directly from the signed run file weakens a copy error.")
        second = cause("Different protocol revision","An earlier protocol could specify the method named in the draft.",
                       "Matching signed protocol IDs and effective dates would exclude a revision change.")
        check = "Compare the signed acquisition method and detector channels with the draft source and protocol date."
        yes = "If the label alone is wrong, report the verified method and detector separately."
        no = "If protocols differ, trace each result to its acquisition version before pooling."
    elif kind=="sample_count":
        n = len(rec["population_evidence"])
        clue = f"Check the draft revision date against the {n} indexed ID cells." if n else "The source population still needs verification."
        first = cause("Stale manuscript denominator","A draft count can survive a roster revision. "+clue,
                      "A dated accession list supporting the draft count would challenge a stale denominator.")
        second = cause("Different inclusion or disposition rules","Excluded or pending accessions can separate enrollment from the final analysis count.",
                       "Identical accession keys and inclusion flags in both snapshots rule out an analysis-set change.")
        check = "Diff the signed accession roster, exclusions and draft analysis list by ID, then recompute the denominator."
        yes = "If the roster verifies the workbook count, update the draft denominator and dependent results."
        no = "If membership differs, trace each unmatched accession and report separate populations until reconciled."
    elif kind=="unit" or not comparable:
        unit = obs if kind=="unit" else rec["raw_unit"]
        other = claimed if kind=="unit" else rec["paper_unit"]
        first = cause("Unit label copied without rescaling",f"A header edit can replace {unit} with {other} while retaining all numerals.",
                      "Consistent rescaling of the matched values would refute a label-only error.")
        second = cause("Conversion factor applied incorrectly",f"Moving from {unit} to {other} requires checking the scale and dimension of the export.",
                       "A verified conversion worksheet reproducing every matched value weakens a factor error.")
        check = "Compare source export units and paired numerals with the conversion worksheet, including any review limits."
        yes = "If only the label changed, restore the source unit and audit every affected table caption."
        no = "If values changed, reproduce the conversion and rescreen in common units before comparison."
    elif kind=="threshold":
        first = cause("Superseded review rule","A workorder can retain the prior trigger after a procedure revision.",
                      "A single signed rule effective on both dates would exclude a version change.")
        second = cause("Wrong decision boundary selected","Review and disposition rules may use separate cutoffs for the same variable.",
                       "If the procedure defines just one cutoff, check manual entry instead.")
        check = "Retrieve dated procedure revisions. Match each cutoff to its units, effective date and decision role."
        yes = "If a rule expired, document the applicable revision and rescreen the affected records."
        no = "If both cutoffs apply, separate their decision roles and withhold disposition pending authorization."
    elif rec.get("working"):
        first = cause("Different inclusion filter","An unrecorded exclusion changes the mean of nonmissing rows.",
                      "Identical row keys and missing-value masks would rule out filtering.")
        second = cause("Different weighting","A mean of group means can weight individual rows unequally.",
                       "Matching per-row weights and formulas rule out this mechanism.")
        check = "Compare the draft inclusion mask with the indexed rows, then reproduce the formula and row weights."
        yes = "If membership differs, state the population used by each estimate and recompute on a common set."
        no = "If membership agrees, verify weights and rounding before changing the reported mean."
    else:
        a,b = str(obs),str(claimed)
        clue = ("A single character substitution maps the displayed values." if
                len(a)==len(b) and sum(x!=y for x,y in zip(a,b))==1 else
                "A shifted source row could associate another sample's reading with this record.")
        first = cause("Draft transcription error",clue,"A direct import of the draft value from a dated source export would challenge manual entry.")
        second = cause("Earlier processing version","Reprocessing can change a result while preserving its accession key.",
                       "Identical source files, reduction parameters and export hashes would rule out a version change.")
        check = "Match the accession and original export to the draft edit history, then compare processing versions."
        yes = "If the draft entry was copied incorrectly, correct it and reassess decisions against the retained raw value."
        no = "If exports differ, reproduce both reductions from acquisition records before selecting a result."
    return dict(causes=[first,second],check=check,if_confirmed=yes,if_rejected=no)


def compare(result, t, i, j, raw, row, paper, text, working, populations, workorder):
    e = cite(t,i,j,raw)
    kind = classify(text,raw)
    claimed = parse_claim(text,kind)
    obs = numeric(raw) if numeric(raw) is not None else raw
    if working:
        obs = working["value"]
    raw_unit, claimed_unit = UNIT.search(t["headers"][j]), UNIT.search(text)
    unit_column = next((k for k,h in enumerate(t["headers"]) if re.match(r"(?i)^(?:units?\b|单位)",h)),None)
    unit_ev = None
    if unit_column is not None and UNIT.fullmatch(row[unit_column].strip()):
        raw_unit = UNIT.search(row[unit_column])
        unit_ev = cite(t,i,unit_column,row[unit_column])
        result["evidence"].append(unit_ev)
    comparable = not (kind in ("value","threshold") and raw_unit and claimed_unit
                      and normal(raw_unit[0])!=normal(claimed_unit[0]))
    numeric_pair = isinstance(obs,(float,int)) and isinstance(claimed,(float,int))
    diff = obs-claimed if comparable and numeric_pair else None
    match = math.isclose(obs,claimed,rel_tol=1e-10,abs_tol=1e-12) if numeric_pair else normal(obs)==normal(claimed)
    status = "unresolved" if claimed is None else ("match" if comparable and match else "conflict")
    reason = {"method":"Verify the signed method and detector separately",
              "unit":"Compare the unit labels before converting values",
              "threshold":"Check the original cutoff, units and decision role",
              "sample_count":"Verify inclusion criteria",
              "value":"Compare at the reported precision"}.get(kind)
    rec = dict(e,authority="raw_measurement",paper=paper,kind=kind,observed=obs,claimed=claimed,
               status=status,deviation=diff,physical_row=i,column=t["headers"][j],
               unit_evidence=unit_ev,raw_unit=raw_unit[0] if raw_unit else None, paper_unit=claimed_unit[0] if claimed_unit else None,
               reason="Unit mismatch, numerical contrast withheld" if not comparable else
               "No unique parse" if claimed is None else reason)
    if working:
        rec["working"] = working
        rec["reason"] += ". "+working["operation"].capitalize()+" across nonmissing cells"
    if kind=="sample_count":
        rec["raw_unit"] = rec["paper_unit"] = "records"
    links = {}
    ident = identity_column(t)
    if kind=="sample_count" or working:
        refs,note = population(t,working,populations)
        links.update(population_evidence=refs,population_note=note)
        result["evidence"].extend(refs)
        rec["reason"] += ". "+note
    elif kind=="value" and ident is not None and j!=ident and row[ident].strip():
        identity = cite(t,i,ident,row[ident])
        links.update(identity_evidence=identity,specimen_id=row[ident])
        result["evidence"].append(identity)
        rec["reason"] += f". ID {row[ident]} at {identity['original_coordinate']}."
    elif kind=="threshold":
        refs = [e]+([unit_ev] if unit_ev else [])
        if len(workorder)==1:
            refs.extend(next(iter(workorder.values())))
        links["threshold_evidence"] = refs
    rec.update(links)
    result["reconciliation"].append(rec)
    result["evidence"].append(e)
    if status=="unresolved":
        result["limits"].append(f"Unresolved {kind} claim at {paper['source_file']} {paper['original_coordinate']}")
    if status=="conflict":
        addr, doc = e["original_coordinate"], paper["original_coordinate"]
        diagnosis = paper_diagnosis(rec,comparable)
        diagnosis["check"] = f"{addr} ↔ {paper['source_file']} {doc}. "+diagnosis["check"]
        criterion = ("Units must agree before numerical comparison." if not comparable else
                     "Numerical tolerance 1e−10 relative or 1e−12 absolute." if numeric_pair else
                     "Require matching normalized "+kind+" labels.")
        result["anomalies"].append(dict(e,**links,kind="paper_"+kind+"_conflict",observed=obs,baseline=claimed,
            deviation=diff if diff is not None else f"{obs} vs {claimed}",paper=paper,
            threshold=criterion,
            summary=f"{addr} raw {kind.replace('_',' ')} {obs} vs paper {doc} {claimed}.",
            **diagnosis))


def analyze(tables, docs, case):
    result = {k:[] for k in ("reconciliation","anomalies","trends","limits","blockers","evidence","unresolved_claims")}
    by_addr = defaultdict(list)
    by_sample = defaultdict(list)
    by_kind = defaultdict(list)
    populations = defaultdict(list)
    settings = case.get("thresholds",{}) if isinstance(case.get("thresholds"),dict) else {}
    workorder = {}
    for key,rule in settings.items():
        workorder[key] = [dict(source_file="case.json",original_coordinate=path,quote_or_value=v)
                          for path,v in json_leaves({"thresholds":{key:rule}})]
        result["evidence"].extend(workorder[key])
    for t in tables:
        if t.get("formulas"):
            result["limits"].append(t["sheet"]+" uses cached Excel results. Verify formulas and recalculation date.")
        ident = identity_column(t)
        if ident is not None and t["rows"] and not CONTROL.search(t["sheet"]):
            populations[t["source_file"]].append(t)
        for i,r in t["rows"]:
            name = r[ident if ident is not None else 0].strip()
            if name and numeric(name) is None:
                by_sample[name.casefold()].append((t,i,r))
        previous = None
        for i,j,v,row in cells(t):
            # Preserve physical IDs, headers, setting labels, units and sparse row anchors.
            if t["sheet"] or previous!=i:
                result["evidence"].append(cite(t,i,j,v))
            previous = i
            if j==1:
                for key,ok in (("method",METHOD.search(v)),("threshold",THRESHOLD.search(row[0])),("sample_count",SAMPLE.search(row[0]))):
                    if ok:
                        by_kind[key].append((t,i,j,v,row))
            by_addr[(t["sheet"].lower(),col(j),i)].append((t,i,j,v,row))
    for t in tables:
        screen(t,result,settings,by_kind,workorder)
    for name,entries in docs.items():
        fields = dict(entries) if name.lower().endswith(".json") else {}
        for coord,line in entries:
            e = dict(source_file=name,original_coordinate=coord,quote_or_value=line,authority="paper_claim")
            result["evidence"].append(e)
            text = str(line)
            if coord.startswith("/"):
                parent,field = coord.rsplit("/",1)
                if field in ("cell","sheet","coordinate","sample_id") and parent+"/value" in fields:
                    continue
                if not field.isdecimal():
                    text = field.replace("~1","/").replace("~0","~")+" "+text
                if field=="value":
                    cell = fields.get(parent+"/cell",fields.get(parent+"/coordinate",""))
                    sheet = fields.get(parent+"/sheet","")
                    anchor = str(sheet)+"!"+str(cell) if sheet and "!" not in str(cell) else str(cell)
                    text = " ".join(map(str,(anchor,fields.get(parent+"/sample_id",""),
                                               fields.get(parent+"/kind",""),text,fields.get(parent+"/unit",""))))
            anchors = list(CELL.finditer(text))
            bindings,working = [],None
            if anchors:
                for k,m in enumerate(anchors):
                    vals = by_addr[((m[1] or m[2]).lower(),m[3].upper(),int(m[4]))]
                    if len(vals)==1:
                        stop = anchors[k+1].start() if k+1<len(anchors) else len(text)
                        body = text[m.end():stop]
                        if len(anchors)==1:
                            body = text[:m.start()]+" "+body
                        bindings.append((vals[0],body))
            else:
                matches = contextual(by_sample,text) or by_kind.get(classify(text,""),[])
                if len(matches)==1:
                    bindings.append((matches[0],text))
                elif not matches:
                    group = aggregate(tables,text)
                    if group:
                        anchor,working = group
                        bindings.append((anchor,text))
            for (t,i,j,raw,row),body in bindings:
                compare(result,t,i,j,raw,row,e,body,working,populations,workorder)
            if (not bindings and (anchors or NUMBER.search(text) or METHOD.search(text) or UNIT.search(text) or THRESHOLD.search(text))) or len(bindings)<len(anchors):
                result["unresolved_claims"].append(dict(e,kind=classify(text,""),numbers=NUMBER.findall(text),
                    methods=METHOD.findall(text),units=UNIT.findall(text),reason="No unique record and field binding. Verify scope manually."))
    # Do not transfer a QC verdict across runs without actual run linkage.
    for a in result["anomalies"]:
        if not re.search(r"concentration|浓度",a.get("column",""),re.I):
            continue
        controls = [r for r in result["trends"] if r["source_file"]==a["source_file"] and
                    CONTROL.search(r["sheet"]) and
                    r["sheet"]!=a["original_coordinate"].split("!")[0] and r["n"]>1]
        if controls:
            details = [f"{r['sheet']} {r['column']} spans {min(v for _,v in r['operands']):g}–"
                       f"{max(v for _,v in r['operands']):g} through {r['coordinates'][-1]}" for r in controls]
            a["causes"].append(cause("Wrong calibration coefficients",
                "Using a stale calibration curve could bias the entire run. Check the coefficients used for this accession.",
                ". ".join(details)+". Stable controls in the same sequence would weaken a uniform shift. Verify run linkage."))
    if result["unresolved_claims"]:
        result["limits"].append(f"{len(result['unresolved_claims'])} passage(s) require manual binding. See unresolved_claims.")
    return result
