"""Join reviewed business fields to verified, fixed workorder placements."""
import json
import re

from catalog import COPY, require
from mapping import reason, resolve_docs


def item_keys(wo, name):
    contract = wo.get("output_contract")
    if not isinstance(contract,dict):
        return set()
    props = contract.get("properties")
    array = props.get(name,{}) if isinstance(props,dict) else {}
    item = array.get("items") if isinstance(array,dict) else None
    if not isinstance(item,dict):
        return set()
    return set(item.get("properties",{})) | set(item.get("required",[]))


def fixed_inventory(wo):
    return bool(wo["required_operations"] and "src" in item_keys(wo,"inventory"))


def structured_search(wo, patch):
    return bool("src" in item_keys(wo,"searches") or isinstance(patch.get("searches"),list)
                or (patch.get("searches") and isinstance(patch["searches"],dict)
                    and any(isinstance(v,dict) for v in patch["searches"].values())))


def reviewed_searches(audit, patch, current, issues):
    """Return only choices bound to a known query and a verified, readable primary."""
    docs, ids = resolve_docs(audit)
    wo = audit["workorder"]
    placed = {r["src"]:r.get("canonical_src",r["src"]) for r in current
              if r.get("status")=="ok" and r["op"] in (COPY-{"quarantine"})|{"reuse"}
              and not reason(docs[r["src"]])}
    requested = {r["id"] for r in wo["searches"] + wo["explicit_questions"]}
    rows = patch.get("searches",[])
    if isinstance(rows,dict):
        rows = [dict(v,id=k) if isinstance(v,dict) else v for k,v in rows.items()]
    if not isinstance(rows,list):
        issues.append("searches 需填对象数组")
        rows = []
    answers = {}
    for r in rows:
        try:
            require(isinstance(r,dict),"每项须为对象")
            q = r.get("id")
            require(q in requested and q not in answers,"题号未知或重复")
            ref = r.get("src")
            p = ids.get(ref,ref)
            require(p in placed,"来源未授权或未落库")
            p = placed[p]
            require(not reason(docs[p]),"主件受限")
            answers[q] = dict(r,src=p)
        except (TypeError,ValueError) as exc:
            issues.append(f"searches 未采纳 {str(exc)[:100]}")
    for q in sorted(requested - answers.keys(),key=str):
        issues.append(f"{q} 待指定来源和答案")
    return answers


def inventory_fields(audit, values, patch, issues):
    """Short IDs expand only in reference columns. Literal business codes stay literal."""
    docs, ids = resolve_docs(audit)
    rows, cols = patch.get("rows",{}), patch.get("columns",[])
    if isinstance(cols,str):
        cols = [v for v in re.split("[, ，]+",cols) if v]
    if not isinstance(cols,list) or not all(isinstance(c,str) and c for c in cols) or len(cols)!=len(set(cols)):
        issues.append("columns 应为不重复的列名数组")
        cols=[]
    if not isinstance(rows,dict):
        issues.append("rows 需按文档 ID 填写")
        rows={}
    index = {row["src"]:row for row in values["inventory"]}
    for row in index.values():
        row["action"] = "duplicate" if row["disposition"]=="reuse" else row["disposition"]
    for key,raw in rows.items():
        try:
            src=ids.get(key,key)
            require(src in index and not reason(docs[src]),"来源未知或受限")
            base=index[src]
            if isinstance(raw,list):
                require(len(raw)==len(cols),"值与列名个数不同")
                raw=dict(zip(cols,raw))
            require(isinstance(raw,dict),"需对象或数组")
            extra={}
            for k,v in raw.items():
                require(k not in base and k not in ("dest","destination","source","target"),"操作与系统字段只读 "+k)
                if v and (k.endswith("_src") or k in ("previous","canonical")):
                    v=ids.get(v,v)
                    require(v in docs and v!=src and not reason(docs[v]),"关联来源无效")
                    if base["disposition"]=="reuse" and k!="previous":
                        require(any(a["src"]==src and a.get("canonical_src")==v
                                    for a in values["alias_resolutions"]),"关联与主件不符")
                extra[k]=v
            base.update(extra)
        except (TypeError,ValueError) as exc:
            issues.append(f"rows {key} 未采纳 {str(exc)[:100]}")
    restored = [f"{a['src']} → {a['dst']}" for a in values["change_records"] if a["op"]=="restore"]
    values["recovery"] = ("从保留原件按清单 src 重新取件，先核对源 SHA-256，再按原权限复制到空的 dst。"
                          "复读目标，核对与源及清单的完整 SHA-256 一致。重复件核对主件落点，最后运行 replay_verify.py。"
                          + ("恢复路径 " + "、".join(restored) if restored else ""))


def report_selection(report, result, native):
    """Print final projected fields, never mix lexical candidates with reviewed choices."""
    report.extend(["","## 经核对的原生字段"])
    for key in dict.fromkeys(["inventory","searches","recovery",*native]):
        if key not in result:
            continue
        rows = result[key] if isinstance(result[key],list) else [result[key]]
        for row in rows:
            report.append(f"- {key}　" + json.dumps(row,ensure_ascii=False))
