#!/usr/bin/env python3
"""Materialize, reconcile and independently replay a research library. Offline, single writer."""
from pathlib import Path
import argparse
import json
import re
import subprocess
import sys

from audit_output import run_audit
from catalog import load, require, save
from delivery import project, put, read_patch
from doc_extract import audit_input_library, validate_output_contract
from execute_plan import DATA, operate
from handover import index_for, views
from fixed import fixed_inventory, inventory_fields, structured_search, report_selection
from mapping import mapped_views, describe_inputs, FIELDS
from inspect_library import _format_brief
from integrity import check_roots, safe_output, _token_digests


def combine(state, patch):
    combined = {**state, **patch}
    for key in ("native","answers","rows","searches"):
        if isinstance(patch.get(key),dict):
            before = state.get(key,{})
            combined[key] = {**(before if isinstance(before,dict) else {}),**patch[key]}
    if isinstance(patch.get("operations"),list):
        prior = state.get("operations",[])
        if not isinstance(prior,list):
            prior = []
        touched = {a.get("src") for a in patch["operations"] if isinstance(a,dict) and isinstance(a.get("src"),str)}
        combined["operations"] = [r for r in prior if isinstance(r,dict) and isinstance(r.get("src"),str) and r.get("src") not in touched] + patch["operations"]
    return combined


def publish(inp, work, out, raw):
    check_roots(inp,out,work)
    work.mkdir(parents=True,exist_ok=True)
    out.mkdir(parents=True,exist_ok=True)
    audit = audit_input_library(inp,work_dir=work)
    wo, issues = audit["workorder"], []
    previous = work/"run_state.json"
    state = load(previous) if previous.is_file() else {}
    if state:
        require(state.get("controls") == wo["control_sha256"],"Changed controls. Keep this run and use new roots.")
    state["controls"] = wo["control_sha256"]
    try:
        patch = read_patch(raw)
    except DATA as exc:
        issues.append("补丁解析失败，沿用已验证项 " + str(exc)[:160])
        patch = {}
    denied = getattr(audit,"withheld_tokens",set())
    if any(t in denied for t in _token_digests(json.dumps(patch,ensure_ascii=False))):
        issues.append("补丁包含疑似受限标识符，已拒绝")
        patch = {}
    fixed = fixed_inventory(wo)
    if isinstance(patch.get("native"),dict):
        if isinstance(patch["native"].get("searches"),list) and any(
                isinstance(item,dict) and "src" in item for item in patch["native"]["searches"]):
            patch["searches"]=patch["native"].pop("searches")
        if fixed and "inventory" in patch["native"]:
            patch["native"].pop("inventory")
            issues.append("inventory 由操作记录生成，请只用 rows 补业务列")
    patch = combine(state.get("patch",{}),patch)
    for k in list(patch):
        if k not in FIELDS and k not in {"metadata_overrides","version_decisions","operations","answers","native"}:
            issues.append(f"未识别补丁字段 {k}")
            patch.pop(k)
    if wo.get("case_parse_error"):
        issues.append(wo["case_parse_error"])
    if not wo.get("control_sha256"):
        issues.append("缺少工单，不能确认交付范围。")
    if not (out/"result.json").exists():
        seed = project(wo, dict(status="partial",summary="盘点已完成，正在核对文件落点。",
                                sources=[],uncertainty=["Pending placement and verification"], change_records=[]))
        put(work,out,"result.json",seed)
    save(work/"library_brief.md",_format_brief(audit), generated=True)
    save(work/"library_audit.json",audit, generated=True)
    current, pending, manifest, results, mapping = operate(audit,inp,out,work,patch,issues,state)
    values, report, screen = views(audit,current,pending,manifest,results,patch,issues)
    index = index_for(audit,current)
    if fixed or (not mapping and "rows" in patch):
        inventory_fields(audit,values,patch,issues)
    reviewed = not mapping and structured_search(wo,patch)
    if reviewed:
        values["searches"]=[r["response"] for r in results if r.get("response")]
    if mapping:
        mapped_views(audit,values,report,index,current,mapping,issues)
    companions = {"library_index.json":index, "search_library.py":Path(__file__).with_name("search_library.py").read_bytes(),
                  "version_lineage.json":values["version_reconciliation"],
                  "exceptions_and_recovery.json":values["exceptions_and_recovery"]}
    # Only explicit, recognizable names routed to the relevant actual projection.
    for name in wo["required_files"]:
        try:
            dst = safe_output(out,name)
            base = dst.name
            if dst.exists() or base in ("result.json","handover_report.md","replay_verify.py","SHA256SUMS.txt",
                                       "audit_report.json","directory_tree.txt") or name in companions:
                continue
            if re.search(r"(?i)catalog|metadata|清单|目录|manifest",base) and base.endswith(".csv"):
                companions[name] = (out/"metadata_catalog.csv").read_bytes()
            elif base.endswith(".json") and re.search(r"(?i)manifest|清单",base):
                companions[name] = manifest
            elif base.endswith(".json") and re.search("(?i)index|索引",base):
                companions[name] = index
            elif base.endswith(".json") and re.search("(?i)search|检索",base):
                companions[name] = results
            elif base.endswith(".json") and re.search("(?i)operation|log|日志",base):
                companions[name] = (out/"operations_log.json").read_bytes()
            else:
                issues.append(f"缺少指定附件 {name}")
        except DATA:
            issues.append(f"无效附件路径 {name}")
    for name, data in companions.items():
        if not put(work,out,name,data,mode=0o700 if name.endswith(".py") else 0o600):
            issues.append(f"{name} 外部修改已保留，建议稿在 work/proposed")
    native = patch.get("native",{})
    if not isinstance(native,dict):
        native = {}
        issues.append("native 必须是契约对象")
    values["status"] = "partial" if issues else "completed"
    result = project(wo,values,native)
    checks = validate_output_contract(result,wo)
    if checks["errors"]:
        issues.extend(checks["errors"][:8])
        # Do not let an invalid override replace a valid machine-generated result.
        old = state.get("patch",{}).get("native",{})
        if len(validate_output_contract(project(wo, values, old),wo)["errors"]) < len(checks["errors"]):
            native = old
    if issues and native.get("status") in ("completed","ok","success","complete"):
        issues.append("补丁声称完成但仍有受阻项，保留部分完成状态")
        native = dict(native)
        native.pop("status")
    state["patch"] = {k:patch[k] for k in ("operations","answers")+FIELDS if k in patch}
    state["patch"]["native"] = native
    save(previous,state,generated=True)
    if (out/"handover_report.md").exists() and not (work/"delivery_writes.json").exists():
        issues.append("存在外部交接报告，请核对")
    values["status"] = "partial" if issues else "completed"
    result = project(wo,values,native)
    # A workorder can explicitly prescribe a nonempty marker for no known limitations.
    # Keep arrays, manual entries and actual limitations untouched.
    if (not issues and result.get("uncertainty") == "" and "uncertainty" not in native
            and not values.get("uncertainty")):
        marker = re.search(r"(?i)(?:\buncertainty\b|不确定性|局限性)[^。；;\n]{0,48}?"
                           r"(?:或|填(?:写)?|使用|write\s+|or\s+|use\s+)[\s\x60\"'“「]*(无已知局限|无|none|n/a)(?![\w])",
                           wo["task_md"])
        if marker:
            result["uncertainty"] = marker[1]
    contract=wo.get("output_contract")
    if mapping and isinstance(contract,dict) and contract and all(isinstance(v,str) for v in contract.values()):
        result={k:v for k,v in result.items() if k in contract or k=="case_id"}
        if not issues and re.search(r"(?i)\bcomplete\b",wo["task_md"]) and result.get("status")=="completed":
            result["status"]="complete"
    if fixed or reviewed:
        report_selection(report,result,native)
    if not put(work,out,"result.json",result):
        issues.append("保留外部修改的 result.json，候选在 work/proposed")
    report += ["","## 待办与恢复" if issues else "## 已完成","工作状态 " + ("partial" if issues else "completed"),
               *("- "+item for item in issues)]
    if not put(work,out,"handover_report.md","\n".join(report)+"\n"):
        issues.append("保留外部修改的交接报告，候选在 work/proposed")
    audit_report = run_audit(inp,out,work,pending=issues,inventory=audit)
    result = subprocess.run([sys.executable,"-B","-S",str(out/"replay_verify.py"),"--output-dir",str(out),
                             "--input-dir",str(inp)], capture_output=True,text=True,timeout=90)
    print(values["summary"],"task_complete=",audit_report.get("task_complete"),
          "audit=",audit_report["overall_pass"], "replay=",result.returncode==0)
    if not raw and (mapping or fixed or reviewed) and not audit_report["overall_pass"]:
        print("已留存本轮成果。请核对下列未通过项，沿用原目录执行第二步 --patch，补齐业务字段后复验。")
    for msg in list(dict.fromkeys(audit_report["hard_errors"]+issues+audit_report["warnings"]))[:3 if mapping or fixed or reviewed else 7]:
        print("!",msg[:200])
    if (mapping or fixed or reviewed) and (not raw or issues):
        print(describe_inputs(audit,current,template=bool(mapping)))
    elif not mapping and not fixed and not reviewed:
        print("\n".join(f"{r['id']} {r['src']} → {r['dst'] or '—'} {r['disposition']} {r['role']} "
                        f"{r['authority'].get('evidence','')}" for r in values["inventory"][:25])[:1400])
        print("\n".join(screen)[:1600])
    if issues:
        print("详情",work/"library_brief.md","|",out/"handover_report.md")
    return int(result.returncode != 0)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k,v in (("input","/input"),("work","/app/work"),("output","/app/output")):
        p.add_argument("--"+k,type=Path,default=Path(v))
    p.add_argument("--patch",help="JSON object, a file path or - for stdin")
    args = p.parse_args()
    return publish(args.input,args.work,args.output,args.patch)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DATA + (subprocess.TimeoutExpired,) as exc:
        raise SystemExit("Stopped safely. Keep existing artifacts, inspect the ledger and retry. "+str(exc)[:300])
