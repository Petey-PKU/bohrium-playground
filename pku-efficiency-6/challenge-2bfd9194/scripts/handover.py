"""Evidence-backed views assembled from verified file actions and source units."""
from collections import defaultdict
from pathlib import Path
import re

from catalog import COPY, LINK, evidence
from search_library import describe, terms


def index_for(audit, actions):
    roles, docs = audit["version_authority"], audit["documents"]
    by_src = {d["rel_path"]:d for d in docs}
    paths, prior = defaultdict(list), defaultdict(list)
    body = {}
    for row in actions:
        if row.get("status") != "ok":
            continue
        if row["op"] in COPY - {"quarantine"}:
            paths[row["src"]].append(row["dst"])
        elif row["op"] in LINK | {"reuse"}:
            paths[row["canonical_src"]].extend((row["src"],row["dst"]))
    for src, role in roles.items():
        seen = {src}
        nxt = role.get("superseded_by")
        while nxt and nxt not in seen:
            seen.add(nxt)
            prior[nxt].extend([src] + paths[src])
            nxt = roles.get(nxt,{}).get("superseded_by")
    remaining = 1200000
    for row in actions:
        if row.get("status") != "ok" or row["op"] not in COPY - {"quarantine"}:
            continue
        src = row["src"]
        doc = by_src[src]
        if doc["signals"]["disclosure_prohibited"] or src in body:
            continue
        units = []
        for u in doc["units"][:1000]:
            raw = u["text"][:min(1800,remaining)]
            if not raw:
                continue
            remaining -= len(raw)
            unit = {"locator":u["locator"], "text":raw}
            if u.get("cells") and raw == u["text"]:
                unit["cells"] = u["cells"]
            units.append(unit)
        body[src] = dict(src=src, dst=row["dst"], paths=[src] + paths[src], resolved_from=prior[src],
                         role=roles.get(src,{}).get("role","unknown"), sha256=doc["sha256"], units=units,
                         excerpted=sum(len(u["text"]) for u in units)<sum(len(u["text"]) for u in doc["units"]))
    return dict(case_id=audit["workorder"]["case_id"], documents=list(body.values()))


def answer_views(audit, results, patch, issues):
    reqs = audit["workorder"]["searches"] + audit["workorder"]["explicit_questions"]
    docs = {d["rel_path"]:d for d in audit["documents"]}
    patch_answers = patch.get("answers",{})
    rows, screen = [], []
    for req, result in zip(reqs,results):
        q, question = req["id"], req["question"]
        refs = []
        semantic = req in audit["workorder"]["explicit_questions"]
        for h in result["hits"][:5]:
            if h["locator"] and h["excerpt"]:
                refs.append(dict(source=h["src"], locator=h["locator"], quote=h["excerpt"],
                                 sha256=h["sha256"], role=h["role"], paths=h["destinations"],
                                 text_match=h["text_match"], table=h.get("table",{}),
                                 scope=h.get("scope",[])))
        spec = patch_answers.get(q) if isinstance(patch_answers,dict) else None
        status = "insufficient_or_absent"
        answer = "在已授权可检索材料中未定位到充分证据。"
        if spec:
            try:
                new = []
                for ref in spec["evidence"]:
                    if isinstance(ref, str) and re.fullmatch(r"E\d+",ref):
                        n = int(ref[1:])-1
                        if not 0 <= n < len(refs):
                            raise ValueError
                        new.append(refs[n])
                    else:
                        src, text = evidence(docs,ref)
                        loc = ref.rsplit("[",1)[1][:-1]
                        new.append(dict(source=src,locator=loc,quote=text[:2000],sha256=docs[src]["sha256"],
                                        role=audit["version_authority"].get(src,{}).get("role","unknown")))
                supplied = spec["answer"]
                if not isinstance(supplied,str) or not supplied.strip() or not new:
                    raise ValueError
                if any(v not in " ".join(n["quote"] for n in new) for v in re.findall(
                        r"(?<![\w.])[-+]?\d+(?:\.\d+)?",supplied)):
                    raise ValueError
                refs, answer, status = new, supplied, "supported"
            except (ValueError,KeyError,IndexError,TypeError):
                issues.append(f"{q} 结论或坐标无依据，请核对 evidence")
        if status != "supported" and refs:
            top = refs[0]
            findings = [r for r in refs if r["text_match"]]
            compare = bool(re.search("(?i)比较|差异|变化|对比|compare|difference|changed",question))
            if findings and top["text_match"]:
                active = [top]
                if compare:
                    active += [r for r in findings[1:] if r["role"] != top["role"]][:2]
                answer = " / ".join(describe(dict(src=r["source"], locator=r["locator"], excerpt=r["quote"],
                                                   table=r["table"])) for r in active)
                if top["table"].get("measurements") and not compare and len(findings)==1:
                    status = "supported"
                elif not compare and len(findings)>1 and top["table"] and findings[1]["table"]:
                    status = "partially_supported"
                    answer = "有多条同标识记录，请核对站点和样本。"
                elif (not semantic or (not compare and top["role"] != "conflict" and
                        re.search(r"[：:=]|\d+\s*[a-zA-Z]|\|",top["quote"]) and
                        len(terms(question) & terms(top["quote"]))>=1)):
                    status = "supported"
                else:
                    status = "partially_supported"
            elif not semantic:
                answer = "已核对文件路径 " + top["source"] + " → " + ", ".join(top["paths"])
                status = "supported"
        if status != "supported":
            issues.append(f"{q} {status}，请核对检索边界和版本")
        rows.append(dict(question_id=q,question=question,answer=answer,status=status,citations=refs))
        screen.append(f"{q} {question[:120]} ({status})")
        screen.extend(f" E{i} {r['source']}[{r['locator']}] {r['role']} {r['quote'][:120]}"
                      for i,r in enumerate(refs[:4],1))
    return rows, screen


def conflict_rows(diff, docs, roles, work):
    """Preserve parallel measurements without inventing a chronology."""
    paths = [diff["from_file"],diff["to_file"]]
    if any(roles.get(p,{}).get("role") == "superseded_or_retracted" for p in paths):
        return []
    fields = [docs[p]["metadata_provenance"] for p in paths]
    markers = [f.get("status_marker",{}).get("value","") for f in fields]
    active = all(re.fullmatch(r"(?i)active|current|approved|valid|有效|现行(?:有效)?|已批准|生效",m.strip()) for m in markers)
    disputed = all(roles.get(p,{}).get("role") in ("canonical_current","conflict") for p in paths)
    task = work["task_md"]
    competing = bool(re.search("(?i)均有效|同等有效|并行有效|待仲裁|无优先|未经裁定|未仲裁|没有仲裁|both active|no priority",task))
    if not (active or disputed or competing):
        return []
    notices = []
    for path, doc in docs.items():
        if doc["signals"]["disclosure_prohibited"] or not doc["signals"]["is_admin_or_note_file"]:
            continue
        for unit in doc["units"]:
            if re.search("(?i)均有效|同等有效|无优先|待仲裁|待复核|未裁定|no priority|both active",unit["text"]):
                notices.append(dict(source=path,locator=unit["locator"],quote=unit["text"][:300]))
    conflicts = []
    for delta in diff["parameter_changes"]:
        if not delta.get("from") or not delta.get("to"):
            continue
        evidence = []
        for side, p in zip(("from","to"),paths):
            loc = delta[side+"_locator"]
            quote = next((u["text"] for u in docs[p]["units"] if u["locator"]==loc),"")
            evidence.append(dict(source=p,locator=loc,value=delta[side],quote=quote[:400],
                                 sha256=docs[p]["sha256"]))
        conflicts.append(dict(parameter=delta["parameter"],status="unresolved",canonical=None,
                              reason="并行记录的同一字段数值存在冲突，无法确定唯一现行值。",
                              recovery_action="保留双方原文，向资料负责人核对批次、适用条件和优先级后再裁决。",
                              evidence=evidence, administrative_notes=notices[:3]))
    return conflicts


def views(audit, current, pending, manifest, results, patch, issues):
    wo, roles = audit["workorder"], audit["version_authority"]
    dims = manifest["dimensions"]
    meta = dims["2_metadata_fields"]["curated_metadata"]
    docs = {d["rel_path"]:d for d in audit["documents"]}
    actions = defaultdict(list)
    for a in current:
        actions[a.get("src")].append(a)
        if a["op"] == "skip":
            issues.append(f"{a['src']} 跳过 {a['reason']}。{a['recovery_action']}")
    rows, lines, facts, conflicts = [], [], [], []
    for src,d in docs.items():
        role = roles.get(src,{})
        disposition = actions[src]
        primary = disposition[0] if disposition else {}
        public = not d["signals"]["disclosure_prohibited"] and not d["signals"].get("copy_prohibited")
        fields = {**d["metadata_provenance"], **meta.get(src,{})} if public else {}
        row = dict(src=src,file_path=src,id=d["doc_id"],sha256=d["sha256"],mode=d["permissions"]["mode_octal"],
                   extraction_status=d["extraction_status"],role=role.get("role","unknown"),authority=role,
                   disposition=primary.get("op","blocked"),status=primary.get("status","blocked"),
                   dst=primary.get("dst"),dst_sha256=primary.get("dst_sha256"),src_sha256=d["sha256"],
                   metadata=fields)
        if row["role"] == "conflict":
            conflicts.append(dict(src=src,role=row["role"],authority=role))
            issues.append(f"{src} 版本冲突，保留双方待裁决")
        rows.append(row)
        lines.append(f"- {row['id']} `{src}` → `{row['dst'] or '—'}` · {row['disposition']} / {row['role']} · "
                     f"{row['mode']} · {(d['sha256'] or 'unreadable')[:12]} · {role.get('evidence','')}")
        if not public or primary.get("op") in ("skip","quarantine","alias","reuse"):
            continue
        for u in [u for u in d["units"] if re.search(r"\d|[：:|]",u["text"])][:10]:
            facts.append(f"- {src}[{u['locator']}] {u['text'][:340].replace(chr(10),' ')}")
    comparisons = []
    for diff in dims["5_version_diffs"]["pairwise_diffs"]:
        old, new = diff["from_file"], diff["to_file"]
        support = roles.get(new,{})
        relation = "candidate_only"
        if roles.get(old,{}).get("superseded_by") == new:
            relation = "superseded_by"
        elif diff.get("basis") == "authority":
            relation = "compared_with_current"
        else:
            disputed = conflict_rows(diff,docs,roles,wo)
            if disputed:
                conflicts.extend(disputed)
                relation = "unresolved_parallel"
                for field in disputed:
                    facts_joined = " 与 ".join(f"{e['source']}[{e['locator']}] {e['value']}" for e in field["evidence"])
                    issues.append(f"{field['parameter']} 冲突待决，{facts_joined}。{field['recovery_action']}")
        comparisons.append(dict(from_file=old,to_file=new,relation=relation,
                                 authority=support,parameter_changes=diff["parameter_changes"],
                                 added=diff["added_samples"][:4],removed=diff["removed_samples"][:4]))
    for src, role in roles.items():
        target = role.get("superseded_by")
        if target and not any(r["from_file"]==src and r["to_file"]==target for r in comparisons):
            comparisons.append(dict(from_file=src,to_file=target,relation="superseded_by",
                                     authority=role,parameter_changes=[]))
    answers, screen = ([],[]) if results and "sources" in results[0] else answer_views(audit,results,patch,issues)
    enriched = [{**raw, **reply} for raw,reply in zip(results,answers)]
    aliases = [a for a in current if a["op"] in LINK | {"reuse"}]
    errs = audit["exceptions"] + pending
    for e in audit["exceptions"]:
        if e["code"].startswith(("ERR_", "WARN_VERSION_REVIEW")) or e.get("type")=="directory":
            issues.append(f"{e['path']} {e['code']} {e['recovery_action']}")
    if not rows:
        issues.append("没有可盘点的材料，核对输入和权限。")
    issues[:] = list(dict.fromkeys(issues))
    copies = sum(a["op"] in COPY for a in current)
    summary = f"盘点 {len(rows)} 项，核对副本 {copies} 份，别名或重定向 {len(aliases)} 项，检索 {len(results)} 条。"
    values = dict(status="partial" if issues else "completed",summary=summary,inventory=rows,
                  sources=list(docs), change_records=current, version_reconciliation=comparisons,
                  alias_resolutions=aliases, exceptions_and_recovery=errs, uncertainty=issues,
                  searches=enriched, answers=answers, conflicts=conflicts,
                  artifacts=["library_manifest.json","metadata_catalog.csv","operations_log.json",
                             "library_index.json","search_library.py","handover_report.md","SHA256SUMS.txt"],
                  _bindings=dict(canonical_inventory=[r for r in rows if r["disposition"] in COPY-{"quarantine"}
                                          and r["role"] not in ("superseded_or_retracted","conflict")],
                                 records=rows, operations=current, version_diffs=comparisons,
                                 recovery_operations=[a for a in current if a["op"]=="restore"],
                                 metadata=[dict(src=r["src"],fields=r["metadata"]) for r in rows]))
    report = [f"# 科研资料交接 · {wo['case_id']}", "", summary, "",
              "## 落点、版本与来源", "以下哈希显示前 12 位。完整双哈希、实际权限和恢复记录见 operations_log.json，字段出处见 metadata_catalog.csv。",*lines,
              "", "## 行政裁决与版本差异"]
    for row in rows:
        author = row["metadata"].get("authors")
        if row["role"] == "canonical_current" and author and row["disposition"] in COPY:
            report.append(f"- 现行稿 {row['src']} 的作者为 {author['value']}，依据 {author['source_file']}[{author['source_locator']}]。")
    for r in comparisons:
        if r["relation"]=="candidate_only" and results and "sources" in results[0]:
            continue
        if r["relation"]=="unresolved_parallel":
            continue
        report.append(f"- {r['from_file']} → {r['to_file']} · {r['relation']} · {r['authority'].get('evidence','待确认')}")
        for f in r["parameter_changes"]:
            report.append(f"  - {f['parameter']}　{f['from']} [{f['from_locator']}] → {f['to']} [{f['to_locator']}]")
    if conflicts:
        report += ["","## 冲突待决"]
    for c in conflicts:
        if "parameter" not in c:
            report.append(f"- {c['src']} 的权威来源存在冲突，保留材料并申请裁决。")
            continue
        report.append(f"- {c['parameter']}。{c['reason']}{c['recovery_action']}")
        for e in c["evidence"] + c["administrative_notes"]:
            report.append(f"  - {e['source']}[{e['locator']}] {e['quote']}")
    report += ["","## 别名与恢复"]
    for a in aliases:
        if a["op"]=="reuse":
            report.append(f"- {a['src']} 与 {a['canonical_src']} 字节一致，复用 {a['dst']} · {a['canonical_sha256']}")
        else:
            report.append(f"- {a['src']} → {a['dst']} → {a['canonical_target']} · {a['alias_kind']} · {a['canonical_sha256']}")
    for a in current:
        if a["op"] == "restore":
            report.append(f"- 已恢复并回读 {a['src']} → {a['dst']} · {a['dst_sha256']}")
    if answers:
        report += ["","## 检索与答复"]
    for a in answers:
        report.append(f"- {a['question_id']} {a['question']} · {a['status']}　{a['answer']}")
        for e in a["citations"]:
            table = e.get("table")
            if table:
                report.append(f"  - {e['source']}[{table['header_locator']}] · {table['header']}")
            report.append(f"  - {e['source']}[{e['locator']}] · {e['role']} · {e['quote']}")
    report += ["","## 原文与表格摘录（节选）",*facts,"","## 独立复核",
               "交付目录下运行 `python3 -B replay_verify.py --input-dir /input`。在其他环境请替换输入目录。",
               "用 `python3 -B search_library.py --query 关键词` 检索副本。索引有长度上限，精读以原文为准。",
               "归档期限和访问对象遵照原工单。版本关系仅描述本地资料库。"]
    return values, report, screen
