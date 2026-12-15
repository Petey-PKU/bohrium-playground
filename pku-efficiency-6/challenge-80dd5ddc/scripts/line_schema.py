"""Typed answers backed by numbered physical lines in authorized sources."""
from __future__ import annotations
import hashlib
import re

from delivery import project
from workorder import validate_output_contract


def properties(node):
    return node.get("properties",{}) if isinstance(node,dict) else {}


def columns(props,key):
    spec=props.get(key)
    return properties(spec.get("items")) if isinstance(spec,dict) else {}


def typed(wo):
    props=properties(wo.get("output_contract"))
    item=columns(props,"answers")
    return ({"answer","value","citations","status"}<=item.keys()
            and bool({"id","question_id","qid"}&item.keys())
            and {"path","line","quote"}<=columns(item,"citations").keys())


def has_inventory(wo):
    item=columns(properties(wo.get("output_contract")),"sources")
    return {"path","sha256","duplicate_of"}<=item.keys()


def inventory(lib):
    spec=columns(properties(lib.wo["output_contract"]),"sources").get("duplicate_of",{})
    empty=None if "null" in spec.get("type",[]) and "空字符串" not in lib.wo["task_md"] else ""
    return [dict(path=r["src"],sha256=lib.docs[r["src"]].get("sha256") or "",
                 duplicate_of=r.get("canonical") or empty) for r in lib.sources]


def label(spec,names,task=""):
    allowed=spec.get("enum",[]) or []
    if allowed:
        return next((s for name in names for s in allowed if str(s).casefold()==name),names[0])
    return next((s for s in names if re.search(r"(?<![a-zA-Z_])"+re.escape(s)+r"(?![a-zA-Z_])",task)),names[0])


def collect(raw):
    if isinstance(raw,str):
        return raw.replace(","," ").replace("，"," ").split()
    if isinstance(raw,list):
        return list(raw)
    raise ValueError("give cite as space-separated IDs or evidence as an array")


class NumberedAnswers:
    def __init__(self,lib):
        self.lib=lib
        self.wo=lib.wo
        self.props=properties(self.wo["output_contract"])
        self.item=columns(self.props,"answers")
        self.id_key=next(k for k in ("id","question_id","qid") if k in self.item)
        self.ids={q["id"]:q["id"] for q in self.wo["explicit_questions"]}
        for q in self.wo.get("case_json",{}).get("questions",[]):
            if isinstance(q,dict):
                raw=q.get("id",q.get("question_id",q.get("qid")))
                if str(raw) in self.ids and raw is not None:
                    self.ids[str(raw)]=raw
        s=self.item["status"]
        task=self.wo["task_md"]
        self.yes=label(s,("supported","grounded","answered","verified","有依据","已支持"),task)
        self.no=label(s,("insufficient","insufficient_or_absent","absent","missing","unknown","unsupported","缺证","不足"),task)
        self.complete=label(self.props.get("status",{}),("completed","complete","success","ok","done","已完成"),task)
        self.partial=label(self.props.get("status",{}),("partial","incomplete","partially_completed","部分完成"))
        self.sources=inventory(lib) if has_inventory(self.wo) else [r["src"] for r in lib.sources]

    def build(self,key,item):
        if not isinstance(item,dict) or "value" not in item:
            raise ValueError("provide value (number or null), answer and cite")
        value=item["value"]
        if value is not None and type(value) not in (int,float):
            raise ValueError("value must be a JSON number or null")
        state=self.no if value is None else self.yes
        status=item.get("status",item.get("state",state))
        if status!=state:
            if status in ("supported","insufficient") and (status=="supported")== (value is not None):
                status=state
            else:
                raise ValueError("status must match value: "+state)
        ids=collect(item.get("cite",item.get("citations",item.get("evidence",item.get("ids",[])))))
        clauses=[]
        for claim in item.get("claims",[]):
            if isinstance(claim,list) and claim:
                clauses.append(claim[0])
                ids.extend(claim[1:])
            elif isinstance(claim,dict):
                clauses.append(claim.get("text",claim.get("claim","")))
                ids.extend(collect(claim.get("evidence",claim.get("cite",claim.get("citations",[])))))
            else:
                raise ValueError("invalid claim")
        body=item.get("answer") or "；".join(clauses)
        if not isinstance(body,str) or not body.strip():
            raise ValueError("explain calculation or missing information in answer")
        links=[]
        for token in ids:
            if isinstance(token,dict) and token.get("chunk"):
                token=token["chunk"]
            record=self.lib.citation(token)
            link=dict(path=record["src"],line=record["line"],quote=record["quote"])
            if link not in links:
                links.append(link)
        if value is not None and not links:
            raise ValueError("cite original lines supporting the value")
        return {self.id_key:self.ids[key],"status":status,"answer":body,"value":value,"citations":links}

    def deliver(self,patch,saved,issues,fields):
        answers=[]
        todo=[]
        if not self.ids:
            issues.append("No questions found")
        for key in patch.keys()-self.ids.keys():
            issues.append("Unknown question ID "+str(key))
        for key in self.ids:
            row=None
            for source in (patch,saved):
                if key not in source:
                    continue
                try:
                    row=self.build(key,source[key])
                    if source is patch:
                        saved[key]=source[key]
                    break
                except (ValueError,TypeError,KeyError,AttributeError) as exc:
                    issues.append(key+" "+str(exc))
            if row is None:
                todo.append(key)
                row=self.build(key,dict(value=None,answer="待核对原文并作答。"))
            answers.append(row)
        gaps=[str(r[self.id_key])+" "+r["answer"] for r in answers if r["value"] is None]
        values=dict(case_id=self.wo["case_id"],status=self.partial if todo or issues else self.complete,
                    answers=answers,sources=self.sources,uncertainty="\n".join(gaps+issues) or "无")
        extras={k:v for k,v in fields.items() if k not in ("case_id","status","answers","sources")}
        result=project(self.wo,values,extras)
        problems=validate_output_contract(result,self.wo)["errors"]
        if problems:
            issues.extend(problems[:5])
            values["status"]=self.partial
            result=project(self.wo,values,extras)
        report=["# 逐行核对结果",values["status"],str(result.get("uncertainty",""))]
        for q,r in zip(self.wo["explicit_questions"],answers):
            report.extend(["## "+q["id"]+" "+q["question"],r["status"]+" · "+str(r["value"]),r["answer"]])
            report.extend("- "+c["path"]+" [L"+str(c["line"])+"] "+c["quote"] for c in r["citations"])
        report.extend(issues)
        return result,todo,"\n\n".join(report)+"\n"

    def evidence(self,result):
        return [dict(pointer="/answers/"+str(i),question_id=r[self.id_key],support_status=r["status"],
                     citations=[dict(file_path=c["path"],locator="L"+str(c["line"]),verbatim_quote=c["quote"],
                                     source_sha256=self.lib.docs[c["path"]]["sha256"]) for c in r["citations"]])
                for i,r in enumerate(result["answers"])]

    def verify(self,result,extra):
        errors,ledger,coverage=[],[],[]
        if "sources" in result and result["sources"]!=self.sources:
            errors.append("Source coverage, digest or duplicate mapping mismatch")
        rows=result["answers"]
        if [row.get(self.id_key) for row in rows]!=list(self.ids.values()):
            errors.append("Missing, repeated or reordered question IDs")
        for key,row in zip(self.ids,rows):
            try:
                if self.build(key,row)!=row or any(type(c["line"]) is not int for c in row["citations"]):
                    raise ValueError
                if row["answer"]=="待核对原文并作答。" and result.get("status")==self.complete:
                    raise ValueError
            except (TypeError,ValueError,KeyError):
                errors.append("Check status, value, primary source and full physical lines for "+key)
                continue
            start=len(ledger)
            for c in row["citations"]:
                ledger.append(dict(question_id=key,resolved_path=c["path"],source_sha256=self.lib.docs[c["path"]]["sha256"],
                                   verified_locators=["L"+str(c["line"])],quote_sha256=hashlib.sha256(c["quote"].encode()).hexdigest()))
            coverage.append(dict(question_id=key,evidence_indices=list(range(start,len(ledger))),state=row["status"]))
        if not errors and self.evidence(result)!=extra:
            errors.append("Evidence map diverges from native answers")
        return errors,ledger,coverage
