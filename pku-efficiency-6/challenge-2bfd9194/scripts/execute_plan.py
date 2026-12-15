"""Incremental runner for independent, authorization-checked operations."""
import hashlib
import json

from audit_output import satisfies, verify_entry
from catalog import COPY, LINK, curate, lineage, load, projections, require, save
from delivery import put
from fixed import reviewed_searches, structured_search
from doc_extract import utc_now_iso
from integrity import write_sha256sums
from lib_ops import execute, preflight
from routing import build, skip
from mapping import uses_mapping, mapped_plan, select_sources, reuse

DATA = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError)


def stable(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def corrections(patch, docs, roles, issues, state):
    curated = state.get("metadata_overrides", {})
    decisions = state.get("version_decisions", [])
    proposed = patch.get("metadata_overrides", {})
    if not isinstance(proposed, dict):
        issues.append("metadata_overrides 必须按路径填写")
        proposed = {}
    for src, fields in proposed.items():
        if not isinstance(fields, dict):
            issues.append(f"{src} 元数据格式错误")
            continue
        for k, v in fields.items():
            try:
                clean = curate(docs, {src:{k:v}})
                curated.setdefault(src, {})[k] = clean[src][k]
            except DATA as exc:
                issues.append(f"metadata {src}/{k} 未采纳，请检查坐标和角色：{str(exc)[:130]}")
    proposed = patch.get("version_decisions", [])
    if not isinstance(proposed, list):
        issues.append("version_decisions 必须是数组")
        proposed = []
    for item in proposed:
        try:
            updated = [r for r in decisions if r["canonical"] != item["canonical"]] + [item]
            lineage(docs, roles, updated)
            decisions = updated
        except DATA as exc:
            issues.append(f"版本裁决未采纳，检查方向和公告定位：{str(exc)[:130]}")
    return curated, decisions


def operate(audit, inp, out, work, patch, issues, state):
    docs = {d["rel_path"]: d for d in audit["documents"]}
    roles, wo = audit["version_authority"], audit["workorder"]
    write_sha256sums([(d["sha256"], p) for p, d in docs.items() if d["sha256"]], out / "INPUT_SHA256SUMS.txt")
    if (out / "library_manifest.json").exists():
        old = load(out / "library_manifest.json")
        require(wo["control_sha256"] == old.get("control_sha256"), "Controls changed. Use new work/output directories.")
    mapped = uses_mapping(wo, patch)
    if mapped:
        prepared, fields, cols = mapped_plan(audit,patch,out,issues)
    else:
        prepared = build(audit,patch,issues)
    overrides, decisions = corrections(patch, docs, roles, issues, state)
    save(work / "plan_draft.json", dict(operations=prepared, metadata_overrides=overrides,
                                      version_decisions=decisions), generated=True)
    ledger = "operations_log.json"
    journal = out / ledger
    if journal.exists():
        records = load(journal)
        require(isinstance(records, list) and all(isinstance(r, dict) for r in records), "Invalid operations ledger")
    else:
        records = [dict(op="audit_scan", timestamp=utc_now_iso(), total_files=len(docs))]
        records.extend(dict(op="exception_detected", src=e["path"], code=e["code"],
                            recovery_action=e["recovery_action"]) for e in audit["exceptions"])
        require(put(work, out, ledger, records), "Unmanaged ledger")
    existing = {r["run_key"]:r for r in records if r.get("run_key") and r.get("status") == "ok"}
    pending = []
    order = lambda r: 1 if r["op"] in LINK | {"reuse"} else 2 if r["op"] == "render_preview" else 3 if r["op"] == "bundle_archive" else 0
    current = []
    for item in sorted(prepared, key=order):
        op, src, dst = item["op"], item.get("src"), item.get("dst")
        key = stable(item)
        try:
            if key in existing:
                row = existing[key]
                verify_entry(inp, out, docs, row, records, roles)
                current.append(row)
                continue
            if any(r.get("run_key") == key and r["op"] == "skip" for r in records):
                current.append(next(r for r in records if r.get("run_key") == key))
                continue
            if op=="reuse":
                row = reuse(docs,item,records,out)
            else:
                preflight({"operations":[item]}, docs, roles, out)
                row = execute(inp, out, docs, item, records, roles)
            require(row.get("status") in ("ok","skipped_with_reason"), row.get("reason","Failed"))
            row.update(rule=item.get("rule","workorder/patch"), run_key=key)
            current.append(row)
        except DATA as exc:
            reason = str(exc)[:240]
            issues.append(f"{op} {src} → {dst} 受阻：{reason}")
            row = dict(op="blocked", requested_op=op, src=src, requested_dst=dst, reason=reason,
                       recovery_action="Check authority, permissions, available space and target path, then retry.",
                       status="blocked", run_key=key)
            pending.append(row)
        if not any(r.get("run_key") == key and r.get("status") == row["status"] for r in records):
            records.append(dict(row, timestamp=utc_now_iso()))
            require(put(work, out, ledger, records), "Ledger changed during publication")
    accounted = {r.get("src") for r in records if r.get("status") in ("ok","skipped_with_reason")
                  and r.get("op") in COPY | {"skip","alias","extract_archive","reuse"}}
    for src in sorted(set(docs) - accounted):
        item = skip(src, "No verified placement", "Resolve blocked action or provide an authorized target.")
        row = execute(inp, out, docs, item, records, roles)
        records.append(dict(row, timestamp=utc_now_iso()))
        current.append(row)
    mapping=None
    answers={}
    if mapped:
        selected=select_sources(audit,patch,current,issues)
        mapping=(fields,cols,selected)
    elif structured_search(wo,patch):
        answers=reviewed_searches(audit,patch,current,issues)
        selected={q:[r["src"]] for q,r in answers.items()}
    else:
        selected=None
    if selected is not None:
        for req in wo["searches"]+wo["explicit_questions"]:
            q=req["id"]
            refs=selected.get(q,[])
            marker=dict(op="search",status="ok",id=q,sources=refs,matched=len(refs),
                        query_sha256=hashlib.sha256(req["question"].encode()).hexdigest())
            if not mapped:
                marker["response"]=answers.get(q)
            last=next((r for r in reversed(records) if r["op"]=="search" and r.get("id")==q),{})
            if not all(last.get(k)==v for k,v in marker.items()):
                records.append(dict(marker,timestamp=utc_now_iso()))
    manifest, csv, results = projections(audit, records, overrides, decisions)
    for search in results:
        marker = dict(op="search", status="ok", query_sha256=search["query_sha256"],
                      id=search["id"], matched=search["matched"])
        if not any(all(r.get(k) == v for k,v in marker.items()) for r in records):
            records.append(dict(marker, timestamp=utc_now_iso()))
            counts = manifest["applied_operations_summary"]
            counts["search"] = counts.get("search",0)+1
    for name, obj in [(ledger,records), ("library_manifest.json",manifest), ("metadata_catalog.csv",csv),
                      ("search_results.json",results)]:
        require(put(work, out, name, obj), f"{name} edited externally. Proposed copy in work/proposed/")
    if not put(work, out, "operations-log.json", records):
        issues.append("operations-log.json 已被外部修改，请比对 work/proposed")
    for req in wo["required_operations"]:
        if req["op"] in ("index","build_index","kb_search"):
            continue
        if not any(satisfies(req, r) for r in records if r.get("status") == "ok"):
            issues.append(f"未满足 {req['op']} {req.get('src','')} → {req.get('dst','')}")
    state.update(metadata_overrides=overrides, version_decisions=decisions)
    return current, pending, manifest, results, mapping
