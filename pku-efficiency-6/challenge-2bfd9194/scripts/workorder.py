#!/usr/bin/env python3
"""Workorder parser, native output_contract inspector, operation extractor & intent-aware search engine (v3.0).

Key v3.0 capabilities:
- Parses `/input/case.json` and `/input/task.md` into native output_contract metadata
  (required fields, all properties, nullable flags, `additionalProperties: false`, required files).
- Separates REAL requested recovery/restoration operations (`Recover X to Y`, `Restore X to Y`,
  `case.json#/operations`) from search/question items — never misclassifies recovery as a search!
- Intent-aware alias-forwarding search: when a current-version query names a superseded/old file
  (e.g. `Locate current version for orion_v1.md`), promotes `canonical_current` to rank #1 with
  explicit supersession trace while preserving the historical file as secondary reference!
"""

from __future__ import annotations

import json
import math
import pathlib
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from lib_common import normalize_label, tokenize_bilingual, utc_now_iso


def load_directory_template(template_path: pathlib.Path) -> Dict[str, Any]:
    """Load templates/directory_template.yaml (with safe stdlib fallback)."""
    cfg: Dict[str, Any] = {
        "loaded_from": str(template_path) if template_path.is_file() else "builtin_defaults",
        "max_stem_length": 80,
        "tiers": ["canonical", "versions_archive", "duplicates_aliases", "conflicts_review", "admin_notes", "quarantine"],
        "doc_types": [
            "papers_and_manuscripts", "protocols_and_sop", "datasets_and_tables",
            "figures_and_slides", "code_and_notebooks", "metadata_and_tables",
            "admin_notes_and_manifests", "documents_and_notes", "archives",
        ],
    }
    if not template_path.is_file():
        return cfg
    txt = template_path.read_text(encoding="utf-8", errors="replace")
    try:
        import yaml  # type: ignore
        parsed = yaml.safe_load(txt)
        if isinstance(parsed, dict):
            cfg.update(parsed)
            return cfg
    except Exception:
        pass
    m_len = re.search(r"max_stem_length\s*:\s*(\d+)", txt)
    if m_len:
        cfg["max_stem_length"] = int(m_len.group(1))
    return cfg


def load_metadata_mapping(mapping_path: pathlib.Path) -> Dict[str, Any]:
    """Load templates/metadata_mapping.json cleanly."""
    if mapping_path.is_file():
        try:
            data = json.loads(mapping_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["loaded_from"] = str(mapping_path)
                return data
        except Exception:
            pass
    return {"loaded_from": "builtin_defaults", "fields": {}}


def _extract_type_and_nullable(spec: Any) -> Tuple[Optional[str], bool]:
    if not isinstance(spec, dict):
        return None, False
    nullable = bool(spec.get("nullable"))
    raw_t = spec.get("type")
    if isinstance(raw_t, list):
        if "null" in raw_t:
            nullable = True
        non_null = [str(x) for x in raw_t if str(x) != "null"]
        return (non_null[0] if non_null else None), nullable
    if isinstance(raw_t, str):
        return raw_t, nullable
    return None, nullable


def _extract_field_descriptor(item: Any) -> Tuple[Optional[str], Optional[str], bool]:
    if isinstance(item, str):
        return item.strip() or None, None, False
    if isinstance(item, dict):
        nm = item.get("name") or item.get("key") or item.get("field") or item.get("id")
        if nm:
            et, nul = _extract_type_and_nullable(item)
            return str(nm).strip(), et, nul
    return None, None, False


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

    # Extract native output_contract fields, all properties, nullable flags, and closed-schema flag!
    contract_raw = case_data.get("output_contract") or case_data.get("output_schema") or case_data.get("deliverables")
    contract_fields: List[Dict[str, Any]] = []
    all_contract_properties: List[str] = []
    field_nullable: Dict[str, bool] = {}
    additional_properties_allowed = True
    seen_cf: Set[str] = set()

    def add_cf(name: str, expected_type: Optional[str] = None, nullable: bool = False, source: str = "case.json#/output_contract") -> None:
        if nullable:
            field_nullable[name] = True
        if name and name not in seen_cf:
            seen_cf.add(name)
            contract_fields.append({"name": name, "expected_type": expected_type, "nullable": nullable, "source_locator": source})

    if isinstance(contract_raw, dict):
        if contract_raw.get("additionalProperties") is False:
            additional_properties_allowed = False
        explicit_req: List[str] = []
        prop_types: Dict[str, Optional[str]] = {}
        prop_nullable: Dict[str, bool] = {}
        prop_names: List[str] = []

        for list_k in ("required_fields", "required"):
            if isinstance(contract_raw.get(list_k), list):
                for x in contract_raw[list_k]:
                    nm, et, nul = _extract_field_descriptor(x)
                    if nm:
                        explicit_req.append(nm)
                        if et:
                            prop_types[nm] = et
                        if nul:
                            prop_nullable[nm] = True
        for dict_k in ("fields", "properties"):
            val = contract_raw.get(dict_k)
            if isinstance(val, dict):
                for k, spec in val.items():
                    ks = str(k)
                    prop_names.append(ks)
                    et, nul = _extract_type_and_nullable(spec)
                    if et:
                        prop_types[ks] = et
                    if nul:
                        prop_nullable[ks] = True
            elif isinstance(val, list):
                for item in val:
                    nm, et, nul = _extract_field_descriptor(item)
                    if nm:
                        explicit_req.append(nm)
                        prop_names.append(nm)
                        if et:
                            prop_types[nm] = et
                        if nul:
                            prop_nullable[nm] = True

        if explicit_req:
            for nm in list(dict.fromkeys(explicit_req)):
                add_cf(nm, prop_types.get(nm), prop_nullable.get(nm, False), "case.json#/output_contract/required")
        elif prop_names:
            for nm in list(dict.fromkeys(prop_names)):
                add_cf(nm, prop_types.get(nm), prop_nullable.get(nm, False), "case.json#/output_contract/properties")
        all_contract_properties.extend(prop_names or explicit_req)

        meta_keys = {
            "required_fields", "required", "fields", "properties", "format", "type",
            "description", "files", "artifacts", "required_files", "expected_files",
            "additionalproperties", "$schema", "title", "definitions", "$defs", "examples",
        }
        for k, spec in contract_raw.items():
            if k.lower() not in meta_keys:
                et, nul = _extract_type_and_nullable(spec)
                add_cf(str(k), et, nul, f"case.json#/output_contract/{k}")
                all_contract_properties.append(str(k))
    elif isinstance(contract_raw, list):
        for item in contract_raw:
            nm, et, nul = _extract_field_descriptor(item)
            if nm:
                add_cf(nm, et, nul)
                all_contract_properties.append(nm)

    all_contract_properties = list(dict.fromkeys(all_contract_properties + [c["name"] for c in contract_fields]))

    # Required explicit output files
    required_output_files: List[str] = []
    if isinstance(contract_raw, dict):
        for fk in ("files", "artifacts", "required_files", "expected_files"):
            v = contract_raw.get(fk)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str) and item.strip():
                        required_output_files.append(item.strip())
                    elif isinstance(item, dict) and item.get("path"):
                        required_output_files.append(str(item["path"]).strip())
    required_output_files = list(dict.fromkeys(required_output_files))

    # Extract REAL requested recovery / restore / copy / placement operations (NEVER treat as searches!)
    requested_operations: List[Dict[str, Any]] = []
    op_seq = 0

    def add_op(action: str, source: str, destination: str, src_loc: str, detail: str = "") -> None:
        nonlocal op_seq
        src_clean = source.strip().strip("`'\" ")
        dst_clean = destination.strip().strip("`'\" .,;)")
        if not src_clean or not dst_clean:
            return
        op_seq += 1
        requested_operations.append({
            "operation_id": f"OP-{op_seq:02d}",
            "action": action,
            "source": src_clean,
            "destination": dst_clean,
            "source_locator": src_loc,
            "detail": detail or f"{action} {src_clean} -> {dst_clean}",
        })

    for op_key in ("operations", "recovery_operations", "recovery_tasks", "restore_operations"):
        arr = case_data.get(op_key)
        if isinstance(arr, list):
            for idx, item in enumerate(arr):
                if isinstance(item, dict):
                    act = str(item.get("action") or item.get("op") or item.get("type") or "restore").strip().lower()
                    src = str(item.get("source") or item.get("src") or item.get("from") or item.get("file") or "").strip()
                    dst = str(item.get("destination") or item.get("dst") or item.get("target") or item.get("to") or "").strip()
                    if src and dst:
                        add_op(act, src, dst, f"case.json#/{op_key}/{idx}", str(item.get("reason") or item.get("detail") or ""))

    _RESTORE_EN_RE = re.compile(
        r"^(?:[-*]|\d+[.)、])\s*(?:Recover|Restore|Copy|Place|Move|Archive)\s+[`'\"]?([^\s`'\"]+\.[A-Za-z0-9]{1,8})[`'\"]?\s+(?:to|into|as|->)\s+[`'\"]?([^\n`'\"]+\.[A-Za-z0-9]{1,8})[`'\"]?",
        re.IGNORECASE,
    )
    _RESTORE_ZH_RE = re.compile(
        r"^(?:[-*]|\d+[.)、])\s*(?:恢复|还原|复制|归档|放置)\s*[`'\"]?([^\s`'\"]+\.[A-Za-z0-9]{1,8})[`'\"]?\s*(?:到|至|为|->)\s*[`'\"]?([^\n`'\"]+\.[A-Za-z0-9]{1,8})[`'\"]?",
    )

    # Collect searches/questions cleanly (ONLY real questions or search imperatives — NOT Verify/Recover/List procedural bullets!)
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

    existing_norm = {normalize_label(q["text"]) for q in searches_and_questions}
    if task_text:
        for lno, ln in enumerate(task_text.splitlines(), 1):
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            m_ren = _RESTORE_EN_RE.match(s)
            m_rzh = _RESTORE_ZH_RE.match(s) if not m_ren else None
            if m_ren:
                add_op("restore", m_ren.group(1), m_ren.group(2), f"task.md#L{lno}", s)
                continue
            if m_rzh:
                add_op("restore", m_rzh.group(1), m_rzh.group(2), f"task.md#L{lno}", s)
                continue

            m_q = re.match(r"^(?:[-*]\s+|(?:Q\d+|S\d+|问题\s*\d+|\d+[.)、])\s*[:：]?\s*)(.{3,280}[？?])$", s)
            m_search = re.match(
                r"^(?:[-*]\s+|(?:Q\d+|S\d+|\d+[.)、])\s*[:：]?\s*)((?:(?:Find|Locate|Retrieve|Search)\b|查找|检索|找出|定位).{4,280})$",
                s,
                re.IGNORECASE,
            )
            cand = m_q.group(1).strip() if m_q else (m_search.group(1).strip() if m_search else None)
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

    requirements: List[Dict[str, Any]] = []
    r_seq = 0

    def add_req(op: str, src: str, field: Optional[str] = None, artifact: Optional[str] = None, op_id: Optional[str] = None, detail: str = "") -> None:
        nonlocal r_seq
        r_seq += 1
        requirements.append({
            "requirement_id": f"R{r_seq:02d}",
            "operation": op,
            "operation_id": op_id,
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

    for op in requested_operations:
        add_req("execute_recovery_operation", op["source_locator"], artifact=op["destination"], op_id=op["operation_id"], detail=op["detail"])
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
        "output_contract_all_properties": all_contract_properties,
        "output_contract_nullable": field_nullable,
        "additional_properties_allowed": additional_properties_allowed,
        "required_output_files": required_output_files,
        "requested_operations": requested_operations,
        "searches_and_questions": searches_and_questions,
        "rules": rules,
        "requirements": requirements,
    }


_STRICT_PLACEHOLDER_RE = re.compile(
    r"^(?:todo|tbd|placeholder|pending|stub|\.\.\.|populated\s+in\s+stage\s*\d.*|refine\s+via\s+llm_overrides.*|see\s+manifest(?:\.json)?)$",
    re.IGNORECASE,
)


def _contains_nested_placeholder(val: Any, depth: int = 0) -> bool:
    if depth > 4:
        return False
    if isinstance(val, str):
        return bool(_STRICT_PLACEHOLDER_RE.match(val.strip()))
    if isinstance(val, list):
        return any(_contains_nested_placeholder(x, depth + 1) for x in val[:20])
    if isinstance(val, dict):
        if len(val) == 1:
            only_k, only_v = next(iter(val.items()))
            if str(only_k).lower() in ("note", "ref", "see", "pointer") and isinstance(only_v, str) and (
                _STRICT_PLACEHOLDER_RE.match(only_v.strip()) or only_v.strip().endswith(".json")
            ):
                return True
        return any(_contains_nested_placeholder(v, depth + 1) for v in list(val.values())[:25])
    return False


def is_placeholder_value(val: Any, field_name: Optional[str] = None, require_non_empty: bool = False, nullable: bool = False) -> bool:
    """Detect unfilled/placeholder values while respecting legitimate nullable fields and empty arrays!"""
    if val is None:
        return not nullable
    if isinstance(val, str):
        s = val.strip()
        if not s or _STRICT_PLACEHOLDER_RE.match(s):
            return True
        if field_name and field_name.lower() in ("answers", "qa_answers", "search_results", "recovery_operations", "repair_actions", "summary") and s.endswith(".json"):
            return True
        return False
    if isinstance(val, list):
        if len(val) == 0:
            return require_non_empty
        return _contains_nested_placeholder(val)
    if isinstance(val, dict):
        if len(val) == 0:
            return require_non_empty
        return _contains_nested_placeholder(val)
    return False


_HISTORICAL_QUERY_RE = re.compile(
    r"(?:\bhistorical(?:ly)?\b|\bold(?:er)?\s+version\b|\bprevious\s+version\b|\bsuperseded\b|\binitial\s+draft\b|\boriginal\s+draft\b|"
    r"历史版本|旧版|初稿|早期版本|原版|曾用版|作废版)",
    re.IGNORECASE,
)
_CURRENT_QUERY_RE = re.compile(
    r"(?:\bcurrent\b|\blatest\b|\bcanonical\b|\bactive\b|\bauthoritative\b|\breplacement\b|\bnewest\b|现行|最新|当前|正式版|权威版)",
    re.IGNORECASE,
)


def execute_library_searches(
    queries: List[Dict[str, Any]],
    records: List[Dict[str, Any]],
    texts: Dict[str, str],
    identity: Dict[str, Any],
    top_k: int = 5,
    metadata_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Run intent-aware, alias-forwarding BM25 + exact-ID search over the repaired library.

    When a current-version query references a superseded filename/alias (e.g. `Locate current
    version for orion_v1.md`), forwards authority cleanly so `canonical_current` ranks #1!
    """
    doc_by_file = identity["file_to_document"]
    docs_by_id = {d["document_id"]: d for d in identity["documents"]}
    alias_to_doc = identity["alias_index"]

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
        allow_disc = bool(r.get("authorized_for_disclosure", True))
        title = str(mfields.get("title", {}).get("value") or "") if allow_disc else ""
        doi = str(mfields.get("doi", {}).get("value") or "") if allow_disc else ""
        proj = str(mfields.get("project_id", {}).get("value") or "") if allow_disc else ""
        doc_type = str(mfields.get("doc_type", {}).get("value") or "")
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
        wants_historical = bool(_HISTORICAL_QUERY_RE.search(qtext)) and not bool(_CURRENT_QUERY_RE.search(qtext))

        # Layer 1: Direct alias / filename / doc_id forwarding
        direct_doc_hits: Dict[str, List[str]] = {}
        for alias_key, d_ids in alias_to_doc.items():
            if len(alias_key) >= 4 and alias_key in q_low:
                for did in d_ids:
                    if alias_key not in direct_doc_hits.setdefault(did, []):
                        direct_doc_hits[did].append(alias_key)

        # Track superseded files explicitly named in query so we can forward them cleanly to canonical_current!
        forwarded_superseded_by_doc: Dict[str, List[str]] = {}
        for item in indexed_files:
            fid = item["rec"]["file_id"]
            vs = identity["file_version_info"][fid]["version_status"]
            if vs in ("superseded", "draft_or_preprint", "alternate_representation_alias"):
                eids = [eid for eid in item["exact_ids"] if eid in q_low]
                if eids:
                    forwarded_superseded_by_doc.setdefault(item["doc"]["document_id"], []).append(item["rec"]["rel_path"])

        scored: List[Tuple[float, Dict[str, Any], List[str], List[str], List[str]]] = []
        for idx, item in enumerate(indexed_files):
            r = item["rec"]
            doc = item["doc"]
            fid = r["file_id"]
            doc_id = doc["document_id"]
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
            alias_hits = list(direct_doc_hits.get(doc_id, []))
            for eid in exact_id_hits:
                if eid not in alias_hits:
                    alias_hits.append(eid)

            if not matched and not alias_hits and not exact_id_hits:
                continue

            vstatus = identity["file_version_info"][fid]["version_status"]
            forwarded_from: List[str] = []
            if vstatus == "canonical_current" and doc_id in forwarded_superseded_by_doc and not wants_historical:
                forwarded_from = list(dict.fromkeys(forwarded_superseded_by_doc[doc_id]))

            # Intent-aware ranking: for non-historical queries, canonical_current ALWAYS outranks a superseded file
            # in the same family even when the query named the superseded filename!
            alias_bonus = 5.0 * min(3, len(alias_hits))
            if wants_historical:
                exact_bonus = 4.0 if exact_id_hits else 0.0
                status_bonus = 0.5 if vstatus in ("superseded", "draft_or_preprint") else 0.0
            else:
                if vstatus == "canonical_current":
                    exact_bonus = 5.5 if (exact_id_hits or forwarded_from) else 0.0
                    status_bonus = 4.0
                elif vstatus in ("superseded", "obsolete_no_replacement", "draft_or_preprint"):
                    exact_bonus = 1.0 if exact_id_hits else 0.0
                    status_bonus = -1.5
                else:
                    exact_bonus = 3.0 if exact_id_hits else 0.0
                    status_bonus = 0.0

            if item["doc_type"] == "admin_notes_and_manifests" and not exact_id_hits:
                status_bonus -= 0.25
            total = bm25 + alias_bonus + exact_bonus + status_bonus
            scored.append((round(total, 4), item, sorted(matched)[:12], alias_hits, forwarded_from))

        scored.sort(key=lambda x: x[0], reverse=True)
        hits_out: List[Dict[str, Any]] = []
        for sc, item, matched, ahits, fwd_from in scored[:top_k]:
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
            hit_rec: Dict[str, Any] = {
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
            }
            if fwd_from:
                hit_rec["forwarded_from_superseded"] = fwd_from
            hits_out.append(hit_rec)

        blocked_hits: List[Dict[str, Any]] = []
        for r in records:
            if not r["readable"] or r["sniff"].get("is_corrupt") or not r.get("authorized_for_disclosure", True):
                rtoks = set(tokenize_bilingual(r["rel_path"]))
                ov = sorted(q_toks & rtoks)
                if ov or (r["filename"].lower() in q_low):
                    blocked_hits.append({
                        "file_id": r["file_id"],
                        "source_rel_path": r["rel_path"],
                        "reason": "disclosure_restricted" if not r.get("authorized_for_disclosure", True) else (r.get("disposition_hint") or r["sniff"].get("corrupt_reason") or "unreadable"),
                        "permissions_octal": r["permissions_octal"],
                    })

        results.append({
            "query_id": q["query_id"],
            "query": qtext,
            "query_intent": "historical" if wants_historical else "current_or_general",
            "source_locator": q["source_locator"],
            "executed_at": utc_now_iso(),
            "hit_count": len(hits_out),
            "hits": hits_out,
            "blocked_matches": blocked_hits,
            "status": "blocked_by_unreadable" if (blocked_hits and not hits_out) else ("matched" if hits_out else "no_match"),
        })

    return results
