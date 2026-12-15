"""Physical-line projection for workorders requesting a deduplicated JSONL search library."""
from __future__ import annotations
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re

from integrity import safe_output, strict_loads
from lookup import search_lines
from line_schema import typed, NumberedAnswers, has_inventory, inventory


def index_path(wo):
    contract=wo.get("output_contract") or {}
    hint=str(contract.get("index","")) if isinstance(contract,dict) else ""
    text=hint+" "+wo["task_md"]+" "+" ".join(wo.get("required_files",[]))
    if not re.search(r"(?i)原文|逐行|非空行|行号|each line|per line|line number|physical line",text):
        return None
    found=re.search(r"(?i)(?:/app/output/|output/)?([\w./-]+\.jsonl)(?![a-z0-9])",text)
    if found:
        return found[1].removeprefix("./")


def is_native(wo):
    contract=wo.get("output_contract") or {}
    desc=contract.get("answers","") if isinstance(contract,dict) else ""
    return bool(isinstance(desc,str) and re.search("(?i)object|对象|mapping|dictionary|映射",desc)
                and re.search("(?i)state",desc) and re.search("(?i)line",desc))


def dump_lines(records):
    return "".join(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n" for r in records)


def visible_name(value,docs):
    for p,d in docs.items():
        number=str(int(d["doc_id"][1:]))
        if str(value) in (p,d["doc_id"],number,"D"+number):
            return p
    raise ValueError("Unknown source or short document ID")


class LineIndex:
    def __init__(self,audit,options):
        wo=self.wo=audit["workorder"]
        self.path=index_path(wo)
        self.native=typed(wo) or bool(self.path and is_native(wo))
        self.docs=docs={d["rel_path"]:d for d in audit["documents"]}
        self.ids={p:str(int(d["doc_id"][1:])) for p,d in docs.items()}
        self.options=options
        self.records=[]
        self.sources=[]
        self.by_id={}
        self.primary={}
        self.by_line={}
        self.errors=[]
        preferred={visible_name(v,docs) for v in options.get("primary",[])}
        versions={visible_name(k,docs):v for k,v in options.get("versions",{}).items()}
        task=wo["task_md"]
        avoid=set(re.findall(r"非([\u4e00-\u9fff]{1,10}?)(?:件|目录|副本)(?:为准|优先|作|为主)",task))
        prefer=options.get("prefer",[])
        if isinstance(prefer,str):
            prefer=[prefer]
        favor=[p.strip("/")+"/" for p in prefer]
        for p in docs:
            folder=p.partition("/")[0]
            if "/" in p and re.search(r"(?:优先采用|以|首选|优先使用)[`“]?" + re.escape(folder) + r"/?[`”]?(?:下的?|目录)?(?:文件|原件|主件)?(?:为准|优先|作为正本)",task):
                favor.append(folder+"/")
        groups=defaultdict(list)
        for p,d in docs.items():
            if (d["sha256"] and d["extract_ok"] and d["permissions"]["effective_readable"]
                    and not d["signals"]["disclosure_prohibited"] and d["units"]
                    and all(u.get("line_start") for u in d["units"])):
                groups[d["sha256"]].append(p)
        def rank(p):
            role=audit["version_authority"].get(p,{})
            return (p not in preferred,not any(p.startswith(f) for f in favor),
                    any(v in Path(p).parts for v in avoid),
                    bool(re.search(r"(?i)mirror|duplicate|copy|backup|副本|镜像|备份|临时|中转",p)),
                    role.get("source")=="exact_duplicate",role.get("role")!="canonical_current",p)
        for paths in groups.values():
            if len(set(paths)&preferred)>1:
                raise ValueError("Choose one primary per digest")
            owner=min(paths,key=rank)
            for p in paths:
                self.primary[p]=owner
        for p,d in docs.items():
            if p not in self.primary:
                self.sources.append(dict(src=p,state="denied"))
                if (d["permissions"]["effective_readable"] and not d["signals"]["disclosure_prohibited"]
                        and d["extraction_status"] not in ("blocked","withheld")):
                    self.errors.append("No reliable physical lines for "+p)
                continue
            canon=self.primary[p]
            meta=d["metadata_provenance"]
            label=meta.get("version_marker",{}).get("value")
            first=next((u["text"] for u in d["units"] if u["text"].strip()),"")
            matched=re.search(r"(?i)(?:^|[|｜\s(:：_])([rv]\d+(?:\.\d+)*)(?=$|[)）\s|｜,;，；])",str(label or first))
            label=matched[1] if matched else label
            if p in versions:
                label=versions[p]
                if label is not None and (not isinstance(label,str) or not label or label not in d["full_text"]):
                    raise ValueError("Version not present in authorized source "+p)
            self.sources.append(dict(src=p,sha256=d["sha256"],canonical=canon if p!=canon else None,
                                     version=label,state="indexed" if p==canon else "alias"))
            if canon!=p:
                continue
            for unit in d["units"]:
                for n,l in enumerate(unit["text"].split("\n"),unit["line_start"]):
                    if not l.strip():
                        continue
                    row=dict(src=p,line=n,text=l)
                    self.by_line[(p,n)]=row
                    self.by_id[self.ids[p]+"."+str(n)]=row
                    self.records.append(row)
        self.text=dump_lines(self.records)
        self.queries=wo["explicit_questions"]+wo["searches"]
        self.hits=[search_lines(self.records,q["question"],12) for q in self.queries]
        self.rebuild=("在技能目录运行 python3 -B scripts/run.py --input INPUT --work WORK --output OUTPUT。"
                      "独立新建 WORK 和 OUTPUT，按工单权限排除禁读及禁披露件，对可读文本复算 SHA-256 并按字节去重。"
                      "每组按工单和 sources 中的 canonical 取主件。逐行核对 src、从 1 起含空行计数的 line 与原文 text，"
                      f"跳过空白行，应覆盖 {len(groups)} 个主件、{len(self.records)} 行。"
                      f"核对 {self.path} 的 SHA-256 为 {hashlib.sha256(self.text.encode()).hexdigest()}。")
        if options:
            self.rebuild+=" 建库时使用 --patch 中的选项 "+json.dumps(options,ensure_ascii=False)
        self.states=set(re.findall(r"\b(?:supported|conflict|restricted|missing|blocked|absent|insufficient|conflicting_evidence|unavailable|partial)\b",task))
        self.states.update(("supported","conflict","restricted","missing"))

    def citation(self,key):
        if isinstance(key,dict):
            row=self.by_line.get((key.get("src",key.get("path")),key.get("line")))
        else:
            token=str(key)
            m=re.fullmatch(r"(?i)D?0*(\d+)[.:]L?0*(\d+)",token)
            row=self.by_id.get(str(int(m[1]))+"."+str(int(m[2]))) if m else None
        if not row:
            raise ValueError("unknown or non-primary line ID")
        return dict(src=row["src"],line=row["line"],quote=row["text"])

    def answer(self,item):
        if not isinstance(item,dict):
            raise ValueError("use an object with answer, state, cite and note")
        body=item.get("answer")
        state=item.get("state",item.get("status","supported"))
        note=item.get("note","")
        if not isinstance(body,dict) or not body or not isinstance(note,str) or state not in self.states:
            raise ValueError("provide an answer object, a declared state and a note")
        ids=item.get("cite",item.get("ids",item.get("evidence",item.get("citations",[]))))
        if isinstance(ids,str):
            ids=ids.replace(","," ").replace("，"," ").split()
        if not isinstance(ids,list):
            raise ValueError("cite needs space-separated line IDs")
        links=[]
        for k in ids:
            link=self.citation(k)
            if link not in links:
                links.append(link)
        if state=="supported" and (not links or all(v is None for v in body.values())):
            raise ValueError("supported answer needs a value and citations")
        if state!="supported" and not note.strip():
            raise ValueError("explain the limitation or disagreement in note")
        if state in ("conflict","conflicting_evidence") and len(links)<2:
            raise ValueError("cite all sides")
        return dict(state=state,answer=body,citations=links,note=note)

    def screen(self):
        lines=["Cite number.line IDs, e.g. 3.2 for D3 line 2. Tabs and spaces preserved on export."]
        for row in self.sources:
            p=row["src"]
            lines.append("D"+self.ids[p]+" "+p+" "+row["state"]+" "+str(row.get("version") or "")+
                         (" → "+row["canonical"] if row.get("canonical") else ""))
        lines.extend(q["id"]+" "+q["question"] for q in self.queries)
        hints=[s for s in self.wo["task_md"].splitlines() if not any(q["question"] in s for q in self.queries)
               and re.search("(?i)作答|填|状态|单位|answer|status|null|rule|版本|副本|优先|引用|变更|依据|受阻",s)]
        lines.extend(hints[:10])
        ids=list(self.by_id)
        if len(self.text)>5000:
            focus=[self.ids[r["src"]]+"."+str(r["line"]) for hits in self.hits for r in hits]
            ids=list(dict.fromkeys(focus+ids))
        lines.extend(k+" "+self.by_id[k]["text"][:250] for k in ids)
        return "\n".join(lines)[:6500]


def verify_lines(audit,out,work,result,extra=None):
    errors,ledger,coverage=[],[],[]
    path=work/"line_options.json" if work else None
    options=strict_loads(path.read_bytes()) if path and path.exists() else {}
    lib=LineIndex(audit,options)
    if lib.path and safe_output(out,lib.path).read_bytes()!=lib.text.encode():
        errors.append("JSONL index diverges from authorized source lines or primary selection")
    if typed(lib.wo):
        bad,ledger,coverage=NumberedAnswers(lib).verify(result,extra)
        return errors+bad,ledger,coverage
    if not lib.native:
        if has_inventory(lib.wo) and result.get("sources")!=inventory(lib):
            errors.append("Source coverage, digest or duplicate mapping mismatch")
        return errors,ledger,coverage
    if result.get("sources")!=lib.sources or result.get("index")!=lib.path:
        errors.append("Source inventory, aliases or index path differ from source evidence")
    answers=result.get("answers",{})
    for q in lib.wo["explicit_questions"]:
        key=q["id"]
        row=answers.get(key,{})
        if (result.get("status")=="partial" and row.get("state")=="missing" and
                row.get("answer")=={} and row.get("citations")==[] and row.get("note")=="待核对原文并作答。"):
            coverage.append(dict(question_id=key,evidence_indices=[],state="pending"))
            continue
        try:
            if row!=lib.answer(row) or any(type(l.get("line")) is not int for l in row.get("citations",[])):
                raise ValueError
        except (ValueError,KeyError,TypeError,AttributeError):
            errors.append("Check answer state, note, primary path and exact full-line quote for "+key)
            continue
        start=len(ledger)
        for link in row["citations"]:
            src=link["src"]
            ledger.append(dict(question_id=key,resolved_path=src,source_sha256=lib.docs[src]["sha256"],
                               quote_sha256=hashlib.sha256(link["quote"].encode()).hexdigest(),
                               verified_locators=["L"+str(link["line"])]))
        coverage.append(dict(question_id=key,evidence_indices=list(range(start,len(ledger))),state=row["state"]))
    return errors,ledger,coverage


def native_delivery(lib,patch,saved,issues,fields):
    answers={}
    todo=[]
    questions={q["id"]:q["question"] for q in lib.wo["explicit_questions"]}
    if not questions:
        issues.append("Check question IDs and workorder text manually.")
    for key in patch.keys()-questions.keys():
        issues.append("Unknown question ID "+str(key))
    for key in questions:
        if key in patch:
            try:
                lib.answer(patch[key])
                saved[key]=patch[key]
            except (ValueError,KeyError,TypeError) as exc:
                issues.append(key+" "+str(exc))
        if key in saved:
            answers[key]=lib.answer(saved[key])
        else:
            todo.append(key)
            answers[key]=dict(state="missing",answer={},citations=[],note="待核对原文并作答。")
    partial=bool(todo or issues or any(r["state"] not in ("supported","missing","absent") for r in answers.values()))
    complete="complete" if re.search(r"\bcomplete\b",lib.wo["task_md"]) else "completed"
    result=dict(case_id=lib.wo["case_id"],status="partial" if partial else complete,
                answers=answers,sources=lib.sources,index=lib.path,rebuild=lib.rebuild)
    contract=lib.wo["output_contract"]
    result={k:v for k,v in result.items() if k in contract or k=="case_id"}
    for k,v in fields.items():
        if k not in ("case_id","answers","sources","index","status"):
            result[k]=v
    report=["# 逐行文献检索与问答",result.get("status",""),lib.rebuild]
    for key,record in answers.items():
        report.extend(["## "+key+" "+questions[key],record["state"],json.dumps(record["answer"],ensure_ascii=False),
                       record["note"]])
        report.extend("- "+l["src"]+" [L"+str(l["line"])+"] "+l["quote"] for l in record["citations"])
    report.extend(issues)
    return result,todo,"\n\n".join(report)+"\n"
