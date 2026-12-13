#!/usr/bin/env python3
"""Workorder parser, template loader, and alias-forwarding search executor for challenge-2bfd9194 v2.0.

Key v2.0 upgrades:
- Parses case.json + task.md into a unified workorder_plan.json with unique requirement IDs
- Never collides Q1 across multiple arrays (questions + searches + queries)
- Actively loads templates/directory_template.yaml and templates/metadata_mapping.json
- Provides real alias-forwarding search execution & repair-action logging
- Prohibits generic placeholder objects for unknown output_contract fields
"""

from __future__ import annotations

import json
import math
import pathlib
import re
import unicodedata
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from lib_common import normalize_label, tokenize_bilingual, utc_now_iso

PLACEHOLDER_SENTINELS = (
    "Populated in Stage 1",
    "refine via llm_overrides.json",
    "TODO",
    "TBD",
)


def load_directory_template(template_path: pathlib.Path) -> Dict[str, Any]:
    """Parse minimal key/value YAML directory_template.yaml using pure stdlib."""
    defaults = {
        "root": "library/",
        "max_stem_length": 80,
        "tiers": {
            "canonical": "canonical",
            "versions_archive": "versions_archive",
            "duplicates_aliases": "duplicates_aliases",
            "conflicts_review": "conflicts_review",
            "admin_notes": "admin_notes",
            "quarantine": "quarantine",
        },
        "loaded_from": None,
    }
    if not template_path.is_file():
        return defaults
    txt = template_path.read_text(encoding="utf-8", errors="replace")
    defaults["loaded_from"] = str(template_path)
    m_root = re.search(r"^root:\s*(\S+)", txt, re.MULTILINE)
    if m_root:
        defaults["root"] = m_root.group(1).strip()
    m_len = re.search(r"max_stem_length:\s*(\d+)", txt)
    if m_len:
        defaults["max_stem_length"] = int(m_len.group(1))
    return defaults


def load_metadata_mapping(mapping_path: pathlib.Path) -> Dict[str, Any]:
    if mapping_path.is_file():
        try:
            data = json.loads(mapping_path.read_text(encoding="utf-8"))
            data["loaded_from"] = str(mapping_path)
            return data
        except Exception:
            pass
    return {"fields": {}, "loaded_from": None}


def parse_workorder(input_dir: pathlib.Path) -> Dict[str, Any]:
    """Parse /input/case.json and /input/task.md into a unified verifiable workorder plan."""
    case_json_path = input_dir / "case.json"
    task_md_path = input_dir / "task.md"
    case_data: Dict[str, Any] = {}
    task_text = ""

    if case_json_path.is_file():
        try:
            case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            case_data = {"_parse_error": str(exc)}
    if task_md_path.is_file():
        try:
            task_text = task_md_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            task_text = ""

    case_id = (
        case_data.get("case_id")
        or case_data.get("id")
        or case_data.get("task_id")
        or case_data.get("name")
    )
    if not case_id and task_text:
        m = re.search(r"case_id[\"'`:\s=]+([A-Za-z0-9._-]+)", task_text)
        if m:
            case_id = m.group(1)
    if not case_id:
        case_id = input_dir.name or "unknown_case"

    # Extract output_contract fields + optional type hints
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    contract_fields: List[Dict[str, Any]] = []
    seen_cf: Set[str] = set()

    def add_cf(name: str, expected_type: Optional[str] = None, source: str = "case.json#/output_contract") -> None:
        if name and name not in seen_cf:
            seen_cf.add(name)
            contract_fields.append({"name": name, "expected_type": expected_type, "source_locator": source})

    if isinstance(contract_raw, dict):
        explicit_req: Set[str] = set()
        for list_k in ("required_fields", "required"):
            if isinstance(contract_raw.get(list_k), list):
                for x in contract_raw[list_k]:
                    explicit_req.add(str(x))
        prop_types: Dict[str, Optional[str]] = {}
        for dict_k in ("fields", "properties"):
            val = contract_raw.get(dict_k)
            if isinstance(val, dict):
                for k, spec in val.items():
                    prop_types[str(k)] = spec.get("type") if isinstance(spec, dict) else None
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        explicit_req.add(item)
                    elif isinstance(item, dict) and item.get("name"):
                        explicit_req.add(str(item["name"]))
                        prop_types[str(item["name"])] = item.get("type")

        if explicit_req:
            for nm in sorted(explicit_req):
                add_cf(nm, prop_types.get(nm), "case.json#/output_contract/required")
        elif prop_types:
            for nm, et in prop_types.items():
                add_cf(nm, et, "case.json#/output_contract/properties")

        meta_keys = {
            "required_fields", "required", "fields", "properties", "format", "type",
            "description", "files", "artifacts", "required_files", "expected_files",
            "additionalproperties", "$schema", "title", "definitions", "$defs", "examples",
        }
        for k, spec in contract_raw.items():
            if k.lower() not in meta_keys:
                et = spec.get("type") if isinstance(spec, dict) else None
                add_cf(str(k), et, f"case.json#/output_contract/{k}")
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            if isinstance(item, str):
                add_cf(item)
            elif isinstance(item, dict) and item.get("name"):
                add_cf(str(item["name"]), item.get("type"))

    # Required explicit output files
    required_output_files: List[str] = []
    if isinstance(contract_raw, dict):
        for fk in ("files", "artifacts", "required_files", "expected_files"):
            v = contract_raw.get(fk)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        required_output_files.append(item)
                    elif isinstance(item, dict) and item.get("path"):
                        required_output_files.append(str(item["path"]))

    # Collect ALL searches/questions across case.json, companion JSON, and task.md with globally unique IDs
    searches_and_questions: List[Dict[str, Any]] = []
    q_seq = 0
    used_ids: Set[str] = set()

    def add_query_item(orig_id: Optional[str], text: str, kind: str, source_loc: str, raw: Optional[Dict[str, Any]] = None) -> None:
        nonlocal q_seq
        qt = text.strip()
        if not qt:
            return
        q_seq += 1
        if orig_id and orig_id not in used_ids:
            uid = orig_id
        elif orig_id:
            cand = f"{orig_id}__{kind}_{q_seq}"
            sfx = 2
            while cand in used_ids:
                cand = f"{orig_id}__{kind}_{q_seq}_{sfx}"
                sfx += 1
            uid = cand
        else:
            cand = f"Q{q_seq:02d}"
            while cand in used_ids:
                q_seq += 1
                cand = f"Q{q_seq:02d}"
            uid = cand
        used_ids.add(uid)
        searches_and_questions.append({
            "query_id": uid,
            "original_id": orig_id,
            "kind": kind,
            "text": qt,
            "source_locator": source_loc,
            "raw": raw or {},
        })

    for key in ("questions", "queries", "searches", "search_queries", "qa_tasks"):
        arr = case_data.get(key)
        if isinstance(arr, list):
            for idx, item in enumerate(arr):
                if isinstance(item, str):
                    add_query_item(None, item, key, f"case.json#/{key}/{idx}")
                elif isinstance(item, dict):
                    qt = item.get("question") or item.get("query") or item.get("prompt") or item.get("text") or ""
                    oid = str(item.get("question_id") or item.get("search_id") or item.get("query_id") or item.get("id") or "").strip() or None
                    add_query_item(oid, str(qt), key, f"case.json#/{key}/{idx}", item)

    # Also detect explicit question and search/imperative lines in task.md
    existing_norm = {normalize_label(q["text"]) for q in searches_and_questions}
    if task_text:
        for lno, ln in enumerate(task_text.splitlines(), 1):
            s = ln.strip()
            m_q = re.match(r"^(?:[-*]\s+|(?:Q\d+|S\d+|问题\s*\d+|\d+[.)、])\s*[:：]?\s*)(.{3,280}[？?])$", s)
            m_imp = re.match(
                r"^(?:[-*]\s+|(?:Q\d+|S\d+|\d+[.)、])\s*[:：]?\s*)((?:(?:Find|Locate|Identify|Retrieve|Search|List|Verify|Recover)\b|查找|检索|找出|定位|核对|恢复).{4,280})$",
                s,
                re.IGNORECASE,
            )
            cand = m_q.group(1).strip() if m_q else (m_imp.group(1).strip() if m_imp else None)
            if cand and normalize_label(cand) not in existing_norm:
                existing_norm.add(normalize_label(cand))
                add_query_item(None, cand, "task_md_question" if m_q else "task_md_search", f"task.md#L{lno}")

    # Rules & constraints
    forbid_expand = bool(
        case_data.get("forbid_archive_expansion")
        or case_data.get("no_expand_archives")
        or re.search(r"(do\s+not\s+expand\s+archives?|forbid.*extract|禁止解压|不解压)", task_text, re.IGNORECASE)
    )
    rules = {
        "directory_rules": case_data.get("directory_rules") or case_data.get("folder_structure") or case_data.get("taxonomy"),
        "naming_rules": case_data.get("naming_rules") or case_data.get("naming_convention"),
        "metadata_fields": case_data.get("metadata_fields") or case_data.get("required_metadata"),
        "retention_policy": case_data.get("retention_policy") or case_data.get("archiving_rules"),
        "permissions_policy": case_data.get("permissions_policy") or case_data.get("access_rules"),
        "forbid_archive_expansion": forbid_expand,
    }

    # Build structured requirements checklist
    requirements: List[Dict[str, Any]] = []
    r_seq = 0

    def add_req(op: str, src: str, field: Optional[str] = None, artifact: Optional[str] = None, detail: str = "") -> None:
        nonlocal r_seq
        r_seq += 1
        requirements.append({
            "requirement_id": f"R{r_seq:02d}",
            "operation": op,
            "source_locator": src,
            "required_result_field": field,
            "required_artifact": artifact,
            "detail": detail,
            "status": "pending",
            "evidence_refs": [],
        })

    add_req("inventory_and_audit", "runtime_contract", detail="Complete read-only inventory with permissions, hashes, and exception accounting")
    add_req("identity_and_version_repair", "runtime_contract", detail="Resolve logical documents, aliases, administrative version notes, and metadata conflicts")
    add_req("materialize_and_archive", "runtime_contract", artifact="library/", detail="Non-destructive materialization with SHA-256 verification and handover artifacts")

    for cf in contract_fields:
        add_req("populate_contract_field", cf["source_locator"], field=cf["name"], detail=f"Populate output_contract field '{cf['name']}' (expected_type={cf['expected_type']})")
    for rf in required_output_files:
        add_req("deliver_required_file", "case.json#/output_contract", artifact=rf, detail=f"Produce required output file '{rf}'")
    for sq in searches_and_questions:
        add_req("execute_search_or_question", sq["source_locator"], detail=f"[{sq['query_id']}] {sq['text']}")

    return {
        "case_id": str(case_id),
        "generated_at": utc_now_iso(),
        "case_json_present": case_json_path.is_file(),
        "task_md_present": task_md_path.is_file(),
        "case_json": case_data,
        "task_md_full": task_text,
        "output_contract_raw": contract_raw,
        "output_contract_fields": contract_fields,
        "required_output_files": required_output_files,
        "searches_and_questions": searches_and_questions,
        "rules": rules,
        "requirements": requirements,
    }


_STRICT_PLACEHOLDER_RE = re.compile(
    r"^(?:todo|tbd|placeholder|pending|stub|\.\.\.|populated\s+in\s+stage\s*\d.*|refine\s+via\s+llm_overrides.*|see\s+manifest(?:\.json)?)$",
    re.IGNORECASE,
)


def _contains_nested_placeholder(val: Any, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False
        if _STRICT_PLACEHOLDER_RE.match(s):
            return True
        low = s.lower()
        return ("populated in stage 1" in low) or ("refine via llm_overrides" in low)
    if isinstance(val, list):
        return any(_contains_nested_placeholder(x, depth + 1) for x in val)
    if isinstance(val, dict):
        return any(_contains_nested_placeholder(v, depth + 1) for v in val.values())
    return False


def is_placeholder_value(val: Any, field_name: Optional[str] = None, require_non_empty: bool = False) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return True
        if _STRICT_PLACEHOLDER_RE.match(s):
            return True
        low = s.lower()
        if "populated in stage 1" in low or "refine via llm_overrides" in low:
            return True
        if field_name and field_name.lower() in ("answers", "search_results", "searches", "recovery_operations", "repair_actions") and s.lower() in ("manifest.json", "search_results.json", "repair_actions.jsonl"):
            return True
        return False
    if isinstance(val, dict):
        if len(val) == 0:
            return True
        if field_name and field_name.lower() in ("answers", "search_results", "searches", "recovery_operations", "repair_actions"):
            if set(val.keys()) <= {"path", "file", "note", "ref"} and str(val.get("path") or val.get("file") or "").lower().endswith((".json", ".jsonl", ".csv", ".txt")):
                return True
        return _contains_nested_placeholder(val)
    if isinstance(val, list):
        if require_non_empty and len(val) == 0:
            return True
        return _contains_nested_placeholder(val)
    return False


def execute_library_searches(
    queries: List[Dict[str, Any]],
    records: List[Dict[str, Any]],
    texts: Dict[str, str],
    identity: Dict[str, Any],
    top_k: int = 5,
    metadata_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Run real alias-forwarding BM25 + exact-ID search over the repaired library (ZERO unconditional false hits!)."""
    doc_by_file = identity["file_to_document"]
    docs_by_id = {d["document_id"]: d for d in identity["documents"]}
    alias_to_doc = identity["alias_index"]  # lower alias string -> list of doc_ids

    # Build clean deduplicated search corpus (skip exact byte duplicates from IDF skew, attach their aliases!)
    indexed_files: List[Dict[str, Any]] = []
    doc_tokens: List[Counter] = []
    df: Counter = Counter()

    for r in records:
        fid = r["file_id"]
        vstatus = identity["file_version_info"][fid]["version_status"]
        if not r["readable"] or not r.get("authorized_for_processing", True) or r["sniff"].get("is_corrupt") or vstatus == "exact_duplicate_alias":
            continue
        doc_id = doc_by_file[fid]
        doc = docs_by_id[doc_id]
        aliases_str = " ".join(a["alias_value"] for a in doc.get("aliases", []))
        mfields = (metadata_map.get(fid, {}).get("fields") if metadata_map else None) or r.get("metadata_fields") or {}
        title = str(mfields.get("title", {}).get("value") or "")
        doi = str(mfields.get("doi", {}).get("value") or "")
        proj = str(mfields.get("project_id", {}).get("value") or "")
        doc_type = str(mfields.get("doc_type", {}).get("value") or "")
        allow_disc = bool(r.get("authorized_for_disclosure", True))
        body = texts.get(fid, "")[:30000] if allow_disc else ""
        toks = tokenize_bilingual(f"{fid} {doc_id} {r['rel_path']} {aliases_str} {title} {doi} {proj} {body}")
        c = Counter(toks)
        exact_ids = {x.lower() for x in (fid, doc_id, r["rel_path"], r["filename"], doi, proj) if x and len(x) >= 3}
        indexed_files.append({
            "rec": r,
            "doc": doc,
            "len": len(toks),
            "exact_ids": exact_ids,
            "doc_type": doc_type,
            "allow_disclosure": allow_disc,
        })
        doc_tokens.append(c)
        for t in c.keys():
            df[t] += 1

    N = len(indexed_files)
    avgdl = (sum(x["len"] for x in indexed_files) / N) if N else 1.0
    k1, b = 1.5, 0.75

    results: List[Dict[str, Any]] = []
    for q in queries:
        qtext = q["text"]
        q_toks = set(tokenize_bilingual(qtext))
        q_low = qtext.lower()

        # Layer 1: Direct alias / filename / doc_id forwarding
        direct_doc_hits: Dict[str, List[str]] = {}
        for alias_key, d_ids in alias_to_doc.items():
            if len(alias_key) >= 4 and alias_key in q_low:
                for did in d_ids:
                    if alias_key not in direct_doc_hits.setdefault(did, []):
                        direct_doc_hits[did].append(alias_key)

        scored: List[Tuple[float, Dict[str, Any], List[str], List[str]]] = []
        for idx, item in enumerate(indexed_files):
            r = item["rec"]
            doc = item["doc"]
            fid = r["file_id"]
            c = doc_tokens[idx]
            dl = item["len"]
            bm25 = 0.0
            matched: List[str] = []
            for qt in q_toks:
                tf = c.get(qt, 0)
                if tf == 0:
                    continue
                matched.append(qt)
                idf = math.log(1.0 + (N - df[qt] + 0.5) / (df[qt] + 0.5))
                bm25 += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / avgdl))

            exact_id_hits = [eid for eid in item["exact_ids"] if eid in q_low]
            alias_hits = list(direct_doc_hits.get(doc["document_id"], []))
            for eid in exact_id_hits:
                if eid not in alias_hits:
                    alias_hits.append(eid)

            # CRITICAL (A-P0-01): NEVER emit a hit unless >=1 lexical term, alias, or exact ID matched!
            if not matched and not alias_hits and not exact_id_hits:
                continue

            alias_bonus = 6.0 * len(alias_hits) + (4.0 if exact_id_hits else 0.0)
            vstatus = identity["file_version_info"][fid]["version_status"]
            status_bonus = 0.8 if vstatus == "canonical_current" else (-0.4 if vstatus in ("superseded", "obsolete_no_replacement") else 0.0)
            if item["doc_type"] == "admin_notes_and_manifests" and not exact_id_hits:
                status_bonus -= 0.15
            total = bm25 + alias_bonus + status_bonus
            scored.append((round(total, 4), item, sorted(matched)[:12], alias_hits))

        scored.sort(key=lambda x: x[0], reverse=True)
        hits_out: List[Dict[str, Any]] = []
        for sc, item, matched, ahits in scored[:top_k]:
            r = item["rec"]
            fid = r["file_id"]
            allow_disc = item["allow_disclosure"]
            best_ln, best_lno = "", None
            if allow_disc:
                txt = texts.get(fid, "")
                best_ov = 0
                for lno, ln in enumerate(txt.splitlines(), 1):
                    if not ln.strip():
                        continue
                    ov = len(q_toks & set(tokenize_bilingual(ln)))
                    if ov > best_ov:
                        best_ov = ov
                        best_ln = ln.strip()[:240]
                        best_lno = lno
            else:
                best_ln = "[REDACTED: disclosure restricted by policy]"
            hits_out.append({
                "score": sc,
                "document_id": item["doc"]["document_id"],
                "file_id": fid,
                "source_rel_path": r["rel_path"],
                "sha256_prefix": (r["sha256"] or "")[:12],
                "version_status": identity["file_version_info"][fid]["version_status"],
                "disclosure_restricted": not allow_disc,
                "alias_matched": ahits,
                "matched_terms": matched,
                "best_line": best_lno,
                "excerpt": best_ln,
            })

        # Check blocked/unreadable files matching query
        blocked_hits: List[Dict[str, Any]] = []
        for r in records:
            if not r["readable"] or r["sniff"].get("is_corrupt"):
                rtoks = set(tokenize_bilingual(r["rel_path"]))
                ov = sorted(q_toks & rtoks)
                if ov or (r["filename"].lower() in q_low):
                    blocked_hits.append({
                        "file_id": r["file_id"],
                        "source_rel_path": r["rel_path"],
                        "reason": r.get("disposition_hint") or r["sniff"].get("corrupt_reason") or "unreadable",
                        "permissions_octal": r["permissions_octal"],
                    })

        results.append({
            "query_id": q["query_id"],
            "query": qtext,
            "source_locator": q["source_locator"],
            "executed_at": utc_now_iso(),
            "hit_count": len(hits_out),
            "hits": hits_out,
            "blocked_matches": blocked_hits,
            "status": "blocked_by_unreadable" if (blocked_hits and not hits_out) else ("matched" if hits_out else "no_match"),
        })

    return results
