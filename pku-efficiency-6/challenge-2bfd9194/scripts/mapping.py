"""Reviewable value-to-path mapping for workorders with user-defined categories."""
from collections import Counter, defaultdict
from pathlib import Path
import re

from catalog import file_path, require, source
from doc_extract import sha256_file
from lib_ops import check_destination


FIELDS = ("layout", "suffix", "columns", "rows", "searches")
KEYS = {"src", "action", "sha256", "dest", "note", "canonical", "previous"}
RECOVERY = ("以 records 的 src 定位获准的原件，核对 SHA-256 后在新目录按 dest 逐项复制主件。"
            "回读目标并与实测完整哈希逐字比对，按原权限保存。别名复用经核验的主件路径。"
            "拒读项须先获授权，摘要不符项须重新传输并通过预期摘要校验。最后执行 replay_verify.py 核对。")


def uses_mapping(wo, patch):
    if wo["required_operations"]:
        return False
    if "rows" in patch or "layout" in patch:
        return True
    return bool(re.search(r"(?:/|^)[<{][^<>}{\n/]{1,60}[>}](?:/|\.|$|[，。])",wo["task_md"],re.M)
                or wo["case_json"].get("path_template"))


def reason(doc):
    if doc.get("extract_error") == "ERR_SHA256_MISMATCH":
        return ("mismatch","SHA-256 实测摘要与预期不一致，已暂停入库。请重传并重新核验。")
    if not doc["sha256"] or doc["signals"]["disclosure_prohibited"] or doc["signals"].get("copy_prohibited"):
        code = doc.get("extract_error") or "POLICY"
        return ("denied",f"{code}。权限或披露策略阻止交付，请取得授权或脱敏副本。")
    if doc["extraction_status"] in ("blocked","failed") or doc["magic_mismatch"]:
        return ("blocked","格式或提取异常，请复核原件、校验完整性后再处理。")
    return None


def resolve_docs(audit):
    docs = {d["rel_path"]:d for d in audit["documents"]}
    ids = {d["doc_id"]:p for p,d in docs.items()}
    return docs,ids


def render(pattern, src, row):
    """No attribute access, evaluation, or format extensions."""
    p=Path(src)
    fields = dict(row, filename=p.name, stem=p.stem, ext=p.suffix)
    def replace(m):
        val = fields.get(m[1])
        require(type(val) in (int,str) and str(val).strip() and not re.search(r"[/\\{}\x00]",str(val)),
                "Missing or invalid template value: "+m[1])
        return str(val)
    path = re.sub(r"\{([\w-]+)\}",replace,pattern)
    require(path and not re.search("[{}<>]",path),"Unresolved output path")
    return path


def mapped_plan(audit, patch, out, issues):
    docs, ids = resolve_docs(audit)
    layout = patch.get("layout",audit["workorder"]["case_json"].get("path_template"))
    suffix = patch.get("suffix")
    rows = patch.get("rows",{})
    cols = patch.get("columns",[])
    if isinstance(cols,str):
        cols = [v for v in re.split("[, ，]+",cols) if v]
    if not isinstance(cols,list) or not all(isinstance(c,str) and c for c in cols):
        issues.append("columns 应为列名数组")
        cols=[]
    if not isinstance(rows,dict):
        issues.append("rows 应按 ID 分组")
        rows={}
    fields, initial, aliases = {}, {}, {}
    for key, values in rows.items():
        src = ids.get(key,key)
        try:
            require(src in docs,"Unknown document ID")
            if reason(docs[src]):
                continue
            if isinstance(values,str):
                values = dict(canonical=values)
            if isinstance(values,list):
                require(len(values)<=len(cols),"More values than columns")
                values = dict(zip(cols,values))
            require(isinstance(values,dict),"Expected an object or array")
            row = dict(values)
            for k in ("previous","canonical"):
                ref = row.get(k)
                if ref:
                    ref = ids.get(ref,ref)
                    require(ref in docs and ref!=src and not reason(docs[ref]),"Invalid "+k)
                    row[k]=ref
            if row.get("canonical"):
                primary = row["canonical"]
                require(docs[primary]["sha256"] == docs[src]["sha256"], "Alias bytes differ")
                named = audit["version_authority"].get(src,{}).get("canonical_path")
                require(not named or named==primary,"Conflicts with authoritative target")
                aliases[src]=primary
            else:
                dst = row.get("dest") or render(layout,src,row)
                file_path(out,dst)
                initial[src]=dst
            fields[src]=row
        except (ValueError,TypeError,KeyError,OSError) as exc:
            issues.append(f"{key} 路径映射无效 {str(exc)[:120]}")
    counts = Counter(initial.values())
    final = {}
    for src,dst in initial.items():
        try:
            if counts[dst]>1:
                require(isinstance(suffix,str) and suffix,"Provide suffix for all colliding members")
                extra = render(suffix,src,fields[src])
                p = Path(dst)
                dst = p.with_name(p.stem+extra+p.suffix).as_posix()
            file_path(out,dst)
            final[src]=dst
        except (ValueError,TypeError,KeyError,OSError) as exc:
            issues.append(f"{src} 目标冲突 {str(exc)[:120]}")
    counts=Counter(final.values())
    valid={src:dst for src,dst in final.items() if counts[dst]==1}
    # One rejected lineage field must not suppress an independent authorized placement.
    for src,row in fields.items():
        prior = row.get("previous")
        seen = {src}
        while prior:
            if prior in seen or prior not in valid or docs[prior]["sha256"]==docs[src]["sha256"]:
                issues.append(f"{src} 直接前版缺失、同字节或存在环")
                row["previous"]=None
                break
            seen.add(prior)
            prior = fields[prior].get("previous")
    actions=[]
    for src,d in docs.items():
        primary=aliases.get(src)
        if src in valid:
            actions.append(dict(op="copy", src=src, dst=valid[src], on_collision="error", rule="reviewed layout"))
        elif primary in valid:
            actions.append(dict(op="reuse", src=src, dst=valid[primary], canonical_src=primary, rule="reviewed duplicate"))
        else:
            why = reason(d) or ("pending","等待审核路径映射，尚未落库。")
            actions.append(dict(op="skip",src=src,reason=why[0],recovery=why[1]))
    return actions, fields, cols


def reuse(docs, item, records, out):
    src, primary, dst = item["src"],item["canonical_src"],item["dst"]
    first, ref = source(docs,src),source(docs,primary)
    check_destination(first,dst)
    require(src!=primary and not reason(first) and not reason(ref),"Reuse denied")
    require(any(r.get("status")=="ok" and r.get("op") in ("copy","restore","ingest")
                and r.get("src")==primary and r.get("dst")==dst for r in records),"Missing verified primary")
    target = file_path(out,dst)
    h = sha256_file(target)
    require(h == first["sha256"] == ref["sha256"],"Mismatched primary")
    require(not (target.stat().st_mode & 0o666 & ~first["permissions"]["stat_mode"]),
            "Primary permissions exceed source")
    return dict(op="reuse",status="ok",src=src,dst=dst,src_sha256=h,dst_sha256=h,canonical_src=primary,
                canonical_target=dst,canonical_sha256=h,sha256_verified=True,exact_byte_match=True)


def select_sources(audit, patch, current, issues):
    docs, ids = resolve_docs(audit)
    selection = patch.get("searches",{})
    if not isinstance(selection,dict):
        issues.append("searches 需要从问题编号到主件编号数组的映射")
        selection={}
    placed = {r["src"]:r.get("canonical_src",r["src"]) for r in current
              if r.get("status")=="ok" and r["op"] in ("copy","restore","ingest","reuse")}
    out={}
    for req in audit["workorder"]["searches"]+audit["workorder"]["explicit_questions"]:
        q=req["id"]
        targets=selection.get(q)
        out[q]=[]
        if not isinstance(targets,list):
            issues.append(f"{q} 待选择已入库主件 ID")
            continue
        for name in targets:
            if not isinstance(name,str) or ids.get(name,name) not in placed:
                issues.append(f"{q} 引用了未落库条目 {name}")
                continue
            p=placed[ids.get(name,name)]
            if p not in out[q]:
                out[q].append(p)
    return out


def mapped_views(audit, values, report, index, current, mapping, issues):
    fields,cols,selections = mapping
    docs,_ = resolve_docs(audit)
    actions = {r.get("src"):r for r in current}
    keys = list(dict.fromkeys([k for k in cols if k not in KEYS]+[
        k for row in fields.values() for k in row if k not in KEYS]))
    records, registry = [], defaultdict(list)
    report += ["","## 字段与恢复",RECOVERY]
    for src,doc in docs.items():
        op=actions.get(src,{})
        row=fields.get(src,{})
        denied = reason(doc)
        if denied:
            entry=dict(src=src,action=denied[0],note=denied[1])
            if denied[0]=="mismatch":
                entry["sha256"]=doc["sha256"]
        elif op.get("status")=="ok":
            primary=op.get("canonical_src")
            native=fields.get(primary,row)
            info = {k:native.get(k) for k in keys}
            note="主件与副本 SHA-256 一致，复用主件落点。" if primary else "已回读，源件与目标 SHA-256 一致。"
            note += str(row.get("note") or "")
            prior=row.get("previous") if not primary else None
            if prior:
                def fragment(path):
                    return " / ".join(f"{path}[{u['locator']}] {u['text'][:100]}"
                                      for u in docs[path]["units"][:3] if u["text"].strip()).rstrip("。")
                note += " 前版摘录 " + fragment(prior) + "。本版摘录 " + fragment(src) + "。"
            if prior and actions.get(prior,{}).get("status")!="ok":
                issues.append(f"{src} 前版未落库，请核对")
            entry=dict(info,src=src,action="alias" if primary else "copied",sha256=doc["sha256"],
                       dest=op["dst"],previous=prior,canonical=primary,note=note)
            if not primary:
                for key,val in info.items():
                    if isinstance(val,str) and val and src not in registry[val]:
                        registry[val].append(src)
                report.append(f"- {src}　{info}　前版 {prior or '—'}　{note}")
        else:
            entry=dict(src=src,action="pending",note="待确认列映射和安全目标后落库。")
        records.append(entry)
    for item in index["documents"]:
        item["fields"] = {k:fields.get(item["src"],{}).get(k) for k in keys}
    index["by_value"]=dict(registry)
    values.update(records=records,searches=selections,recovery=RECOVERY)
    values["_bindings"]["records"]=records
    for q,sources in selections.items():
        report.append(f"- {q}　" + ("、".join(sources) or "未选中主件"))
    return records


def describe_inputs(audit,current,template=False):
    lines=["待映射资料（填 layout、columns、rows，见 SKILL）" if template else
           "固定路径已按工单执行。补 columns、rows、searches 对象数组和 native，见 SKILL。"]
    ids={d["rel_path"]:d["doc_id"] for d in audit["documents"]}
    moves={r["src"]:r for r in current if r.get("src")}
    budget=max(120,min(540,3600//max(len(ids),1)))
    for d in audit["documents"]:
        src=d["rel_path"]
        blocked=reason(d)
        move=moves.get(src,{})
        action=(d["sha256"] or "-")[:9] if template else move.get("op","blocked")
        if move.get("canonical_src"):
            action+="="+ids[move["canonical_src"]]
        excerpts=" ".join(f"[{u['locator']}]{u['text'].strip()}" for u in d["units"]
                          if u["text"].strip()) if not blocked else blocked[1]
        if len(excerpts)>budget:
            excerpts=excerpts[:budget]+"…"
        lines.append(f"{d['doc_id']} {src} {action} {excerpts}")
    return "\n".join(lines)
