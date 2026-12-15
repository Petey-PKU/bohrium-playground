"""Compact answer decisions -> exact cited claims, sidecar mappings and human report."""
from __future__ import annotations

import json
import re
from evidence import pointer_join, resolve_pointer, ANSWERS, _body, _name, measurements, DERIVED
from lookup import parts

STATUS = {"blocked":"blocked_by_access_or_format", "absent":"insufficient_or_absent",
          "conflict":"conflicting_evidence", "partial":"partially_supported", "supported":"supported"}
BLOCKED, ABSENT = STATUS["blocked"], STATUS["absent"]
OLD = "superseded_or_retracted"
ROLE = {OLD:"historical_comparison", "conflict":"conflict_evidence"}


def compact(s,n=180):
    s = " ".join(str(s).split())
    return s[:n] + ("…" if len(s)>n else "")


class Book:
    def __init__(self, kb, audit, results):
        self.kb, self.audit = kb,audit
        self.docs = {d["rel_path"]:d for d in kb["documents"]}
        self.chunks = {c["chunk_id"]:c for c in kb["chunks"]}
        self.where = {(c["rel_path"],c["locator"]):c["chunk_id"] for c in kb["chunks"]}
        self.scope = list(dict.fromkeys(c["rel_path"] for c in kb["chunks"]))
        self.results = {r["id"]:r for r in reversed(results)}
        self.questions = {q["id"]:q["question"] for q in audit["workorder"]["explicit_questions"]}
        self.exceptions = {e["path"]:e for e in audit["exceptions"]}

    def context(self,c):
        """Citable table headers, explicit version markers, and local rulings."""
        p = c["rel_path"]
        meta = self.docs[p]["metadata_provenance"]
        marker = meta.get("version_marker",{}).get("source_locator")
        refs = [(p,c.get("header_locator")), (p,marker)]
        auth = self.kb["version_authority"].get(p,{})
        refs.extend(re.findall(r"([^;\[]+)\[([^\]]+)\]",auth.get("evidence","")))
        for path,loc in refs:
            key = self.where.get((path.strip(),loc))
            if key and key != c["chunk_id"]:
                yield key

    def candidates(self,qid):
        r = self.results.get(qid,{})
        ids = [h["chunk_id"] for h in r.get("hits",[])]
        # A direct file mention still offers a way to inspect the named source
        # in cross-lingual cases, even if lexical retrieval did not match.
        for p in r.get("named_files",[]):
            if not any(self.chunks[k]["rel_path"] == p for k in ids):
                ids.extend([k for k,c in self.chunks.items() if c["rel_path"] == p][:3])
        return list(dict.fromkeys(ids + [t for k in ids for t in self.context(self.chunks[k])]))

    def cite(self, items):
        if isinstance(items,(str,dict)):
            items = [items]
        if not isinstance(items,list):
            raise ValueError("use a list of evidence IDs")
        citations, seen = [],set()
        def add(raw):
            spec = {"chunk":raw} if isinstance(raw,str) else raw
            key = spec.get("chunk",spec.get("id")) if isinstance(spec,dict) else None
            if not isinstance(key,str):
                raise ValueError("expected an evidence ID")
            key,_,suffix = key.partition("#")
            if key not in self.chunks:
                raise ValueError("unknown ID " + compact(key,50))
            c = self.chunks[key]
            cell = spec.get("cell",suffix)
            opts = [(name,t) for name,t in parts(c,cell) if t.strip()]
            if not opts or (cell and all(name != cell for name,_ in opts)):
                raise ValueError("check cell on " + key)
            p,role = c["rel_path"],c["version_role"]
            marker = self.docs[p]["metadata_provenance"].get("version_marker",{}).get("value")
            for name, text in opts:
                if len(opts)>24 and not cell:
                    raise ValueError(key+" wide table, select a cell")
                quote = spec.get("quote",text)
                if not isinstance(quote,str) or not quote.strip() or quote not in text:
                    raise ValueError("quote must be verbatim in "+key)
                if (key,name,quote) in seen:
                    continue
                seen.add((key,name,quote))
                use = ROLE.get(role,"administrative" if self.docs[p]["is_admin_or_note_file"] else "primary_evidence")
                requested = spec.get("role",use)
                if role == OLD and requested not in ("historical_comparison","historical_target"):
                    raise ValueError("old version cannot be primary "+key)
                if role == "conflict" and requested not in ("conflict_evidence","comparison"):
                    raise ValueError("unresolved version "+key)
                link = dict(file_path=p, locator=c["locator"], source_sha256=c["sha256"],
                            version_role=role, verbatim_quote=quote, citation_role=requested)
                if marker:
                    link["version_label"]=marker
                if name:
                    link["cell"]=name
                for field in ("page","paragraph_index","sheet","row","line_start","line_end","slide","table_index"):
                    if c.get(field) is not None:
                        link[field]=c[field]
                citations.append(link)
            return c
        selected = [add(item) for item in items]
        for c in selected:
            for k in self.context(c):
                if len(list(parts(self.chunks[k])))<=24:
                    add(k)
        return citations

    def answer(self,qid,patch,child=False):
        if isinstance(patch,list) and patch:
            patch = {"answer":patch[0],"evidence":patch[1] if len(patch)==2 and isinstance(patch[1],list) else patch[1:]}
        if not isinstance(patch,dict):
            raise ValueError("use [answer, ID, ...] or an object")
        body = patch.get("answer",patch.get("claim",patch.get("text","")))
        if not isinstance(body,str):
            raise ValueError("expected answer text")
        status = patch.get("support_status",patch.get("status","supported"))
        status = STATUS.get(status,status)
        if status not in STATUS.values():
            raise ValueError("unknown status")
        obj = dict(question_id=qid,support_status=status)
        if child:
            obj.pop("question_id")
        claims = patch.get("claims",[])
        if claims:
            if child or not isinstance(claims,list):
                raise ValueError("use one list of atomic claims")
            obj["claims"] = [self.answer(qid,c,True) for c in claims]
            body = body or "；".join(c["claim"] for c in obj["claims"])
        if status == STATUS["conflict"] and not re.search("(?i)冲突|分歧|矛盾|conflict|disagree", body):
            body = "证据冲突 / Conflicting evidence. " + body
        refs = self.cite(patch.get("evidence",patch.get("ids",patch.get("cite",[]))))
        if refs:
            obj["citations"] = refs
        if status == BLOCKED:
            files=patch.get("blocked",patch.get("blocked_files",self.results.get(qid,{}).get("blocked_files")))
            if isinstance(files,str):
                files=[files]
            byid={d["doc_id"]:p for p,d in self.docs.items()}
            files=[byid.get(p,p) for p in files or []]
            if not files or any(p not in self.docs or p in self.scope and self.docs[p]["extraction_status"]=="complete" for p in files):
                raise ValueError("specify the real blocked path(s)")
            reasons=[self.docs[p].get("extract_error") or self.docs[p]["extraction_status"] for p in files]
            default=" ".join(dict.fromkeys(self.exceptions.get(p,{}).get("recovery_action","Request an authorized readable copy.") for p in files))
            obj.update(blocked_files=files, recovery_action=patch.get("recovery_action",patch.get("recovery")) or default,
                       blocked_reasons=reasons)
            body=body or "受阻 / Blocked. "+"；".join(p+" ("+r+")" for p,r in zip(files,reasons))
        elif status in (ABSENT,STATUS["partial"]):
            missing=patch.get("missing",patch.get("missing_evidence")) or self.questions[qid]
            if not self.scope:
                raise ValueError("no searchable units, use blocked with actual sources")
            obj.update(missing_evidence=missing,searched_scope=self.scope)
            body=body or ("可检索范围内没有直接依据 / No evidence found for "+str(missing))
        allrefs = refs + [l for c in obj.get("claims",[]) for l in c.get("citations",[])]
        if status not in (ABSENT,BLOCKED) and not allrefs:
            raise ValueError("answer needs evidence IDs")
        if status==STATUS["conflict"] and len({(l["source_sha256"],l["locator"]) for l in allrefs}) < 2:
            raise ValueError("cite both sides of conflict")
        # Only reject plain contradictions. A unit split over a table header
        # and a value cell or a derived comparison goes to human review.
        direct=set(measurements(body))
        available={v for link in refs for v in measurements(link["verbatim_quote"])}
        units={u for _,u in available}
        if (not claims and len(direct)==1 and len(available)==1 and direct!=available and
                len({l["file_path"] for l in refs if l["citation_role"]!="administrative"})==1 and
                not DERIVED.search(body) and not any(l.get("cell") for l in refs)):
            if (next(iter(direct))[1] in units or next(iter(direct))[0]==next(iter(available))[0]):
                raise ValueError("quantity or unit conflicts with the single cited measurement")
        if not body.strip():
            raise ValueError("missing answer text")
        obj["claim" if child else "answer"]=body
        return obj

    def draft(self,qid):
        r=self.results.get(qid,{})
        if r.get("blocked_files") and set(r["named_files"])==set(r["blocked_files"]):
            return self.answer(qid,{"status":"blocked"})
        # Bounded literal extracts only. A retrieval hit does not certify entailment.
        claims=[]
        for hit in r.get("hits",[])[:8]:
            key = hit["chunk_id"]
            if len(hit["text"])>400 or hit["text_length"]>400:
                continue
            try:
                links=self.cite([key])
            except ValueError:
                continue
            claims.append(dict(claim=hit["rel_path"]+" ["+hit["locator"]+"] "+hit["text"],
                               citations=links))
        obj=dict(question_id=qid,support_status="pending_review",answer="待逐项确认 / Review retrieved passages.")
        if claims:
            obj["claims"]=claims
        elif self.scope and not r.get("named_files"):
            obj = self.answer(qid,{"status":"absent","answer":"关键词首检未命中。尚需核对同义词和未覆盖材料。"})
        return obj

    def screen(self, todo, cap=6500):
        lines=[]
        for d in self.docs.values():
            marker=d["metadata_provenance"].get("version_marker",{}).get("value","")
            detail=d["extract_error"] or d["version_role"]+" "+marker
            lines.append(f"{d['doc_id']} {d['rel_path']} {detail}".strip())
        for d in self.kb["version_diffs"][:6]:
            if d["parameter_changes"]:
                lines.append("Diff "+d["from_file"]+" → "+d["to_file"]+" (verify direction)")
        head="\n".join(lines)[:1450]
        shown=set()
        cards=[]
        targets={**self.questions,**{r["id"]:r["question"] for r in self.audit["workorder"]["searches"]}}
        for qid,question in targets.items():
            if qid not in todo and qid in self.questions:
                continue
            ids=self.candidates(qid)
            rows=[qid+" "+compact(question,310)]
            for p in self.results.get(qid,{}).get("blocked_files",[]):
                rows.append("BLOCKED "+self.docs[p]["doc_id"]+" "+p+" "+str(self.docs[p]["extract_error"]))
            for k in ids:
                if k in shown:
                    rows.append("↳ "+k)
                    continue
                ch=self.chunks[k]
                text=next((h["text"] for h in self.results.get(qid,{}).get("hits",[]) if h["chunk_id"]==k),ch["text"])
                if len(text)>200:
                    terms=next((h["matched_terms"] for h in self.results.get(qid,{}).get("hits",[]) if h["chunk_id"]==k),[])
                    pos=next((text.casefold().find(t) for t in sorted(terms,key=len,reverse=True) if t in text.casefold()),0)
                    if pos>140:
                        text="…"+text[pos-80:]
                if ch.get("cells_ref"):
                    text=" ".join(ch["cells_ref"])
                rows.append(k+" "+compact(text,200))
                shown.add(k)
            if not ids and len(rows)==1:
                rows.append("No lexical hit. Check coverage, denied files and synonyms.")
            cards.append(rows)
        # Interleave allocation by question to protect late questions.
        sizes=[1]*len(cards)
        room=cap-len(head)-sum(len(c[0])+1 for c in cards)
        for i in range(1,max(map(len,cards), default=1)):
            for j,c in enumerate(cards):
                if i<len(c) and sizes[j]==i and len(c[i])+1<=room:
                    room-=len(c[i])+1
                    sizes[j]+=1
        body=head+"\n"+"\n".join("\n".join(c[:n]) for c,n in zip(cards,sizes))
        # Offer short, unseen units only when space permits. This helps with
        # cross-language questions without treating these as retrieved hits.
        if len(body)+200<cap and len(self.chunks)<=120:
            extra=[k+" "+compact(c["text"],120) for k,c in self.chunks.items() if k not in shown
                   and self.kb["version_authority"].get(c["rel_path"],{}).get("source")!="exact_duplicate"]
            if extra:
                body+="\nOther indexed units (context only)\n"+"\n".join(extra)
        return body[:cap]


def mapped_answers(result, rows):
    """Bind native responses to claims. Never add evidence fields to a closed contract."""
    by_id={r["question_id"]:r for r in rows}
    result_map={}
    def visit(value,ptr,key=""):
        if isinstance(value,dict):
            for k,v in value.items():
                child=pointer_join(ptr,k)
                if k in by_id and (v==by_id[k]["answer"] or isinstance(v,dict) and _body(v)==by_id[k]["answer"]):
                    result_map.setdefault(k,child)
                elif k not in ("sources","change_records","citations","claims","uncertainty","conflicts","conflicts_found"):
                    visit(v,child,k)
        elif isinstance(value,list):
            for i,v in enumerate(value):
                q=_name(v) if isinstance(v,dict) else None
                if q is None and i<len(rows):
                    q=rows[i]["question_id"]
                if q in by_id and (_body(v)==by_id[q]["answer"] or v==by_id[q]["answer"]):
                    result_map.setdefault(q,pointer_join(ptr,i))
    visit(result,"")
    extra=[]
    for qid,ptr in result_map.items():
        row=by_id[qid]
        if ptr.split("/")[1] in ANSWERS and resolve_pointer(result,ptr)==row:
            continue
        extra.append(dict(pointer=ptr,**{k:v for k,v in row.items() if k!="answer"}))
    return extra,sorted(by_id.keys()-result_map.keys())


def report_md(book, values, issues):
    header=["# 科研资料问答与复核记录", "", "Case "+str(values["case_id"])+" · "+values["status"], values["summary"]]
    for r in values["answers"]:
        q=r["question_id"]
        header.extend(["", "## "+q+" · "+book.questions[q],"",r["support_status"]+" · "+r["answer"]])
        for c in [r]+r.get("claims",[]):
            if "claim" in c:
                header.append("\n**"+c["claim"]+"**")
            for l in c.get("citations",[]):
                p,loc=l["file_path"],l["locator"]+" "+l.get("cell","")
                v=l.get("version_label",l["version_role"])
                header.append("- "+p+" ["+loc.strip()+"] · "+v+" · "+l["source_sha256"][:12]+" · "+
                              l["citation_role"]+" — "+l["verbatim_quote"].replace("\n","\n  "))
            for key in ("missing_evidence","searched_scope","blocked_files","recovery_action"):
                if key in c:
                    header.append("- "+key+" · "+str(c[key]))
    header.extend(["", "## 资料范围与复查", ""])
    for d in book.docs.values():
        header.append("- "+d["rel_path"]+" · "+(d["sha256"] or "no hash")+" · "+d["extraction_status"]+" · "+d["version_role"])
    for e in book.audit["exceptions"]:
        header.append("- "+e["path"]+" · "+e["code"]+" · "+e["recovery_action"])
    for r in values["change_records"]:
        header.append("- "+r["op"]+" "+r["src"]+" → "+r["dst"]+" · verified")
    header.extend(["","六维清单见 library_manifest.json。检索命中只作线索，缺证结论限定于可检索文本。"
                   "按原问题重查可使用 python3 -B search_kb.py search --query '原问题'。"
                   "使用 replay_verify.py 核验哈希和操作记录。"])
    header.extend("- "+i for i in issues)
    return "\n".join(header)+"\n"
