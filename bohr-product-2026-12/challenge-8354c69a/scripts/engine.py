"""Acquire read-only sources, dispatch by content and assemble deterministic facts."""
import hashlib
import json
from pathlib import Path
import re

import curves
import experiment
import materials
import reconcile


def dump(x, pretty=True):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2 if pretty else None)


def read(path):
    def obj(pairs):
        result = dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError("duplicate JSON keys")
        return result
    def reject(x):
        raise ValueError("non-finite number "+x)
    def finite(x):
        n = float(x)
        return n if abs(n)<float("inf") else reject(x)
    return json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=obj,parse_constant=reject,parse_float=finite)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def inventory(root):
    sources = []
    for p in sorted(root.rglob("*")):
        name = p.relative_to(root).as_posix()
        if p.is_symlink() or any(part.startswith(".") for part in Path(name).parts):
            continue
        if p.is_file():
            h = hashlib.sha256()
            with p.open("rb") as file:
                for block in iter(lambda:file.read(262144),b""):
                    h.update(block)
            sources.append(dict(source_file=name,sha256=h.hexdigest(),bytes=p.stat().st_size))
    return sources


def workorder(root):
    blockers = []
    try:
        if (root/"case.json").is_symlink():
            raise ValueError("linked workorder")
        case = read(root/"case.json")
        if not isinstance(case,dict):
            raise ValueError("expected object")
    except (ValueError,OSError) as exc:
        blockers.append("Invalid or missing case.json · "+str(exc).split(":")[0])
        case = {}
    try:
        if (root/"task.md").is_symlink():
            raise ValueError("linked task")
        task = (root/"task.md").read_text(encoding="utf-8-sig")
    except (ValueError,OSError):
        task = ""
    if not case.get("case_id"):
        blockers.append("Missing case_id")
    return case,task,blockers


def analyze(root, exclude=None):
    case,task,blockers = workorder(root)
    sources = inventory(root)
    data = dict(case=case,task=task,sources=sources,blockers=blockers,
                evidence=[],limits=[],anomalies=[],trends=[],pathways=[],sheets=[])
    tables, split_tables, docs, trace_files = [],[],{},[]
    for src in sources:
        name = src["source_file"]
        path = root/name
        ext = path.suffix.lower()
        try:
            if name in ("case.json","task.md"):
                src["role"] = "workorder"
                if name=="case.json":
                    entries = [(k,v) for k,v in materials.json_leaves(case) if not k.startswith("/output_contract/")]
                else:
                    entries = materials.document(path,name,blockers)
                data["evidence"].extend(dict(source_file=name,original_coordinate=k,quote_or_value=v) for k,v in entries)
            elif ext==".m":
                src["role"] = "processing_script"
                trace_files.append(name)
            elif curves.is_trace(path):
                src["role"] = "trace"
                trace_files.append(name)
            elif ext in (".xlsx",".xlsm",".csv",".tsv"):
                src["role"] = "workbook" if ext.startswith(".xls") else "table"
                sheets = (materials.workbook(path,name,blockers) if src["role"]=="workbook"
                          else [materials.delimited(path,name)])
                roles = []
                for t in sheets:
                    # Count at ingestion, including registers and split datasets
                    # that never reach the manuscript comparison.
                    if t["sheet"]:
                        data["sheets"].append(dict(source_file=name,sheet=t["sheet"],headers=t["headers"],
                            header_rows=t["header_rows"],rows=len(t["rows"]),
                            physical_rows=[r for r,_ in t["rows"]],formulas=t.get("formulas",{})))
                    if experiment.recognizes(t,case,task):
                        split_tables.append(t)
                        roles.append("experiment")
                    else:
                        tables.append(t)
                        roles.append("measurements")
                    if not t["rows"]:
                        data["limits"].append(f"{name} {t['sheet']} contains no data rows")
                src["tables"] = roles
            elif ext in (".md",".txt",".pdf",".json",".log",".markdown"):
                src["role"] = "paper" if ext!=".log" else "log"
                entries = list(materials.document(path,name,blockers))
                if not entries:
                    blockers.append(name+" · no readable content, needs_human_verification")
                if src["role"]=="paper":
                    docs[name] = entries
                else:
                    data["evidence"].extend(dict(source_file=name,original_coordinate=k,quote_or_value=v) for k,v in entries)
            else:
                src["role"] = "unparsed"
                blockers.append(name+" · unsupported material, needs_human_verification")
        except Exception as exc:
            src["role"] = "unreadable"
            blockers.append(name+" · "+type(exc).__name__+" "+str(exc)+" · needs_human_verification")
    def merge(key,fn,*args):
        data["pathways"].append(key)
        try:
            part = fn(*args)
            dump(part,False)
            for k,v in part.items():
                if isinstance(v,list):
                    data.setdefault(k,[]).extend(v)
                else:
                    data[k] = v
        except Exception as exc:
            blockers.append(f"{key} failed · {type(exc).__name__} {exc}")
    if trace_files:
        merge("curves",curves.analyze,root,trace_files,tables,case)
    if split_tables:
        merge("experiment",experiment.analyze,split_tables,case,task,exclude)
    if tables or docs:
        # Specimen registers are assessed by exact join, not a second pooled screen.
        registers, assays = [],[]
        for t in tables:
            is_register = (data.get("traces") and any(re.search("sample|specimen|trace|试样",k,re.I) for k in t["headers"])
                           and any(re.search("peak|load|group|force|试验组",k,re.I) for k in t["headers"]))
            (registers if is_register else assays).append(t)
        if assays or docs:
            merge("workbook",reconcile.analyze,assays,docs,case)
    spec = experiment.spec(case,task)
    dataset = spec.get("dataset",spec.get("data_file"))
    if dataset and (spec.get("estimators") or spec.get("models")) and spec.get("mode")!="precomputed":
        if not any(r["mode"]=="executed" and Path(r["source_file"]).name==Path(str(dataset)).name for r in data.get("runs",[])):
            blockers.append("No new experiment executed on requested dataset "+str(dataset))
    if not (data.get("traces") or data.get("runs") or data["trends"]):
        blockers.append("Missing usable experimental data. Supply raw measurements, workbook or split records before inference.")
    for k in ("limits","blockers"):
        data[k] = list(dict.fromkeys(data[k]))
    evidence = {}
    authority = {x["source_file"]:{"paper":"paper_claim","workorder":"workorder","processing_script":"processing_script",
                                   "log":"instrument_log"}.get(x["role"],"raw_measurement") for x in sources}
    def bind(e):
        k = e["source_file"],e["original_coordinate"]
        if k not in evidence:
            evidence[k] = dict(source_file=k[0],original_coordinate=k[1],quote_or_value=e["quote_or_value"],
                               authority=authority.get(k[0],"unknown"),evidence_id=f"E{len(evidence)+1:05d}")
        elif evidence[k]["quote_or_value"]!=e["quote_or_value"]:
            blockers.append(f"Inconsistent transcription at {k}")
        e["evidence_id"] = evidence[k]["evidence_id"]
        e["authority"] = evidence[k]["authority"]
    for e in data["evidence"]:
        bind(e)
    for kind in ("anomalies","reconciliation","unresolved_claims"):
        for i,x in enumerate(data.get(kind,[]),1):
            bind(x)
            if "paper" in x:
                bind(x["paper"])
                x["raw_evidence_id"] = x["evidence_id"]
                x["paper_evidence_id"] = x["paper"]["evidence_id"]
            if x.get("unit_evidence"):
                bind(x["unit_evidence"])
            x["claim_id"] = kind[0].upper()+str(i).zfill(3)
    data["evidence"] = list(evidence.values())
    return data


def evidence_text(facts):
    return "".join(dump(e,False)+"\n" for e in facts["evidence"])


def brief(f):
    lines = ["# Review · "+str(f["case"].get("case_id")), ", ".join(f["pathways"]) or "No pathway",
             "Read case.json and task.md. Native requirements take priority. Work only in agent_review.json.",
             f"{len(f['sources'])} sources · {len(f['sheets'])} workbook sheets · {len(f['evidence'])} indexed observations · {len(f['anomalies'])} candidates"]
    if f.get("sensitivity"):
        lines.append("Check sensitivity[].individual_exclusions alongside joint exclusions. Trace evidence includes peak ties and available shoulders.")
    if any("neighbor_geometry" in r for r in f.get("runs",[])):
        lines.append("Use runs[].neighbor_geometry for exact squared distances through k+1. Verify provenance independently of model predictions.")
    if f.get("reconciliation"):
        lines.append("Follow raw_evidence_id and paper_evidence_id. A reported value cannot establish acquisition frequency or formal release criteria.")
    lines.append("## Review first")
    for k in ("blockers","limits","anomalies","trends","sensitivity","reconciliation","unresolved_claims"):
        items = f.get(k,[])
        if not items:
            continue
        lines.append(f"### {k} · {len(items)} total, first {min(10,len(items))} here. See facts.json for all.")
        for x in items[:10]:
            if isinstance(x,dict):
                text = " ".join(str(x[q]) for q in ("claim_id","evidence_id","source_file","original_coordinate","kind","summary","status","observed","claimed") if q in x)
                if not text:
                    text = dump(x,False)
            else:
                text = str(x)
            lines.append("- "+text[:360]+("…" if len(text)>360 else ""))
    return "\n".join(lines)+"\n"
