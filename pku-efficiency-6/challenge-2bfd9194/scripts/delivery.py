"""Offline, workorder-first output projection and compare-before-replace writes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from integrity import atomic_write, safe_output, strict_loads
from workorder import _schema


def read_patch(raw):
    if raw is None:
        return {}
    text = str(raw).strip()
    if text == "-":
        text = sys.stdin.read()
    elif not text.startswith(("{", "[")):
        p = Path(text)
        if not p.is_file() or p.is_symlink():
            raise ValueError("patch must be a JSON object or a regular file")
        text = p.read_text(encoding="utf-8-sig")
    obj = strict_loads(text)
    if not isinstance(obj, dict):
        raise ValueError("expected an object patch")
    return obj


def put(work, out, name, data, mode=0o600):
    """Remember only this run's writes. Never claim ownership of external files."""
    work, out = Path(work), Path(out)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    dst = safe_output(out, name)
    journal = safe_output(work, "delivery_writes.json")
    records = strict_loads(journal.read_bytes()) if journal.is_file() else {}
    identity = str(dst.resolve())
    if not isinstance(data, (str, bytes)):
        data = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if isinstance(data, str):
        data = data.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    if dst.exists():
        if not dst.is_file():
            raise ValueError("A directory occupies " + name)
        current = hashlib.sha256(dst.read_bytes()).hexdigest()
        if current == digest:
            return True
        if current != records.get(identity):
            proposed = safe_output(work, "proposed/" + name)
            proposed.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(proposed, data)
            return False
        mode &= dst.stat().st_mode & 0o777
    dst.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(dst, data, mode)
    records[identity] = digest
    atomic_write(journal, json.dumps(records, ensure_ascii=False))
    return True


# Exact, local aliases only. A file path is never invented to fill an unknown native field.
GROUPS = (
    ("answers", "responses", "qa_items", "qa_answers", "question_answers", "问答", "回答"),
    ("summary", "overview", "摘要", "handover_summary", "library_summary", "qa_summary"),
    ("status", "run_status", "execution_status", "状态"),
    ("inventory", "file_inventory", "files", "file_list", "documents", "清单"),
    ("version_reconciliation", "version_relationships", "version_relations", "versions", "version_lineage"),
    ("aliases", "alias_resolutions", "alias_records", "alias_mapping"),
    ("operations", "operations_log", "operation_log", "actions", "repaired_operations", "repairs"),
    ("change_records", "changes", "change_log", "变更记录"),
    ("exceptions", "exceptions_and_recovery", "issues", "异常", "blocked"),
    ("uncertainty", "uncertainties", "limitations", "不确定性"),
    ("sources", "source_files", "来源"),
    ("searches", "search_results", "retrieval_results", "query_results"),
    ("conflicts", "conflicts_found", "disputes"), ("metadata", "metadata_catalog"),
    ("question_id", "qid", "query_id"), ("answer", "response", "answer_text", "conclusion"),
    ("citations", "references", "evidence"), ("verbatim_quote", "quote"),
    ("file_path", "rel_path", "path"), ("source", "src", "source_path", "source_rel_path"),
    ("dst", "destination", "target", "target_path", "target_rel_path"),
    ("source_sha256", "src_sha256"), ("target_sha256", "dst_sha256"),
)
NAMES = {k: group for group in GROUPS for k in group}
MISSING = object()


def _lookup(obj, key):
    if key in obj:
        return obj[key]
    for name in NAMES.get(key, ()):
        if name in obj:
            return obj[name]
    if key == "id" and "question_id" in obj:
        return obj["question_id"]
    if key == "status" and "support_status" in obj:
        return obj["support_status"]
    return MISSING


def _status(value, options):
    if not options or value in options:
        return value
    for group in (("completed", "complete", "ok", "success", "done", "已完成", "完成", "成功"),
                  ("partial", "incomplete", "partially_completed", "partial_success", "部分完成", "部分成功"),
                  ("failed", "failure", "error", "失败"),
                  ("supported", "grounded", "有依据"), ("conflicting_evidence", "conflict", "冲突"),
                  ("blocked_by_access_or_format", "blocked", "受阻"),
                  ("insufficient_or_absent", "absent", "insufficient", "缺证"),
                  ("partially_supported", "部分支持")):
        if value in group:
            return next((x for x in options if str(x).casefold() in group), value)
    return value


def project(wo, values, overrides=None):
    """Build a native candidate. Do not mutate inputs, coerce explicit overrides or fake required values."""
    values = dict(values)
    pool = {**values, **values.pop("_bindings", {})}
    pool.pop("_bindings", None)
    pool["case_id"] = values["case_id"] = wo["case_id"]
    raw = wo.get("output_contract")
    schema = _schema(raw, []) if isinstance(raw, (dict, list)) else {}
    overrides = {} if overrides is None else overrides
    if not isinstance(overrides, dict):
        raise ValueError("native overrides must be an object")

    def resolve(spec, depth=0):
        if not isinstance(spec, dict) or depth > 20:
            return {}
        spec = dict(spec)
        ref = spec.pop("$ref", "")
        if isinstance(ref, str) and ref.startswith("#/"):
            target = schema
            for part in ref[2:].split("/"):
                if not isinstance(target, dict):
                    break
                target = target.get(part.replace("~1", "/").replace("~0", "~"))
            if target is not None:
                spec = {**resolve(target, depth+1), **spec}
        for sub in spec.pop("allOf", []):
            sub = resolve(sub, depth+1)
            props = {**spec.get("properties", {}), **sub.get("properties", {})}
            req = list(dict.fromkeys(spec.get("required", []) + sub.get("required", [])))
            spec.update(sub, properties=props, required=req)
        return spec

    def adapt(v, spec, key, depth):
        if depth > 24:
            return MISSING
        spec = resolve(spec)
        choices = spec.get("oneOf", spec.get("anyOf", []))
        if choices:
            nonnull = [s for s in choices if isinstance(s, dict) and s.get("type") != "null"]
            if len(nonnull) == 1 and v is not None:
                spec.update(resolve(nonnull[0]))
        props = spec.get("properties", {})
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = next((t for t in kind if t != "null"), None)
        if v is MISSING:
            if key in ("result", "data", "payload", "deliverables", "library", "report", "output",
                       "results", "handover", "knowledge_base", "details", "成果", "结果") and props:
                v = {k: _lookup(pool, k) for k in props if _lookup(pool, k) is not MISSING}
                if not v:
                    return MISSING
            elif key in pool and depth <= 1:
                v = pool[key]
            else:
                return MISSING
        if key == "case_id":
            return v
        if key in ("status", "support_status", "run_status", "execution_status", "状态"):
            return _status(v, spec.get("enum"))
        if isinstance(v, list) and (kind == "object" or props or key == "responses" and not kind):
            by_id = {}
            for row in v:
                if not isinstance(row, dict):
                    break
                ident = next((row[k] for k in ("question_id","qid","id","rel_path","file_path","src","source")
                              if k in row and row[k] is not None), None)
                if ident is None or str(ident) in by_id:
                    break
                by_id[str(ident)] = row
            else:
                v = by_id
        if isinstance(v, dict) and kind == "array" and key in GROUPS[0]:
            v = [dict(question_id=q, answer=a) if isinstance(a, str) else {"question_id":q, **a}
                 for q, a in v.items() if isinstance(a, (dict, str))]
        if kind == "string":
            if isinstance(v, dict):
                for k in ("answer", "answer_text", "response", "text", "summary", "value", "verbatim_quote"):
                    if isinstance(v.get(k), str):
                        return v[k]
            if isinstance(v, list) and all(isinstance(row, str) for row in v):
                return "\n".join(v)
        if isinstance(v, dict):
            extra = spec.get("additionalProperties", True)
            if depth == 0:
                base = values if not props and extra is not False else {}
                if extra is not False:
                    base = {**base, **{k:values[k] for k in ("case_id","status","summary","sources",
                            "change_records","uncertainty") if k in values}}
            else:
                base = v if extra is not False else {}
            keys = dict.fromkeys([*props, *spec.get("required", []), *base])
            result = {}
            for k in keys:
                if props.get(k) is False or (k not in props and extra is False):
                    continue
                candidate = _lookup(v, k)
                child = adapt(candidate, props.get(k, extra), k, depth+1)
                if child is not MISSING:
                    result[k] = child
            return result
        if isinstance(v, list) and "items" in spec:
            return [adapt(item, spec["items"], "", depth+1) for item in v]
        return v

    obj = adapt(pool, schema, "", 0)
    def merge(dst, addition):
        for k, v in addition.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                dst[k] = merge(dict(dst[k]), v)
            else:
                dst[k] = v
        return dst
    obj = merge(obj, overrides)
    obj["case_id"] = wo["case_id"]
    return obj
