"""Parse case controls and validate native deliveries without imposing a result template."""
from __future__ import annotations
import json
from pathlib import Path
import re

from formats import inspect_permissions_and_symlink, sha256_bytes
from integrity import strict_loads


def _read_control(root, name):
    p = root / name
    if not p.exists() and not p.is_symlink():
        return "", None
    state = inspect_permissions_and_symlink(p, root)
    if not state["effective_readable"] or not state["is_regular_file"] or state["is_symlink"]:
        raise ValueError(name + " blocked or not regular")
    b = p.read_bytes()
    return b.decode("utf-8-sig"), sha256_bytes(b)


def _pick(obj, *keys, default=None):
    return next((obj[k] for k in keys if k in obj and obj[k] is not None), default)


def _rows(raw):
    if isinstance(raw, dict):
        yield from raw.items()
    elif isinstance(raw, list):
        for item in raw:
            yield None, item
    elif isinstance(raw, str):
        yield None, raw


def _questions(blocks, task, problems):
    questions, searches, advisory = [], [], []
    for block in blocks:
        for k in ("questions", "queries", "qa_questions", "qa_items", "prompts", "searches", "search_queries"):
            dest, prefix = (searches, "S") if k.startswith("search") else (questions, "Q")
            for key, item in _rows(block.get(k)):
                qid = key
                if isinstance(item, dict):
                    qid = _pick(item, "id", "question_id", "qid", "query_id", "search_id", default=key)
                    item = _pick(item, "question", "query", "text", "prompt", "terms")
                if not isinstance(item, str) or not item.strip():
                    continue
                if qid is None:
                    qid = prefix + str(len(dest) + 1)
                qid = str(qid)
                if any(q["id"] == qid for q in dest):
                    if not any(q["id"] == qid and q["question"] == item.strip() for q in dest):
                        problems.append("Ambiguous repeated request ID " + qid)
                    continue
                dest.append(dict(id=qid, question=item.strip(), source="case.json:" + k))
    for n, line in enumerate(task.splitlines(), 1):
        s = re.sub(r"^[#>\s*•+-]*(?:\d+[.)、]\s*)?", "", line).strip("* ")
        m = re.match(r"(?i)^[（(\[]?(Q\d+)[）)\]:：.、\s-]+\s*(.+)", s)
        if m and (re.search(r"[?？]", m[2]) or re.match(r"(?i)^(?:report|list|give|find|compare|identify|请|列出|给出|比较)", m[2])):
            if not any(q["id"].casefold() == m[1].casefold() for q in questions):
                questions.append(dict(id=m[1], question=m[2], source=f"task.md:L{n}"))
        elif re.search(r"[?？]", s):
            advisory.append(s)
    return questions, searches, advisory


def _relative(value, prefix):
    return str(value).strip().removeprefix(prefix).removeprefix("./")


def _policies(block, inherited=None):
    """A deny anywhere on the record takes precedence over an allow."""
    if not isinstance(block, dict):
        return
    path = _pick(block, "file", "rel_path", "file_path", "path", "filename", default=inherited)
    path = path if isinstance(path, str) else None
    deny_keys = {"disclosure_prohibited", "prohibited_files", "restricted_files", "do_not_disclose", "embargoed_files"}
    if (any(block.get(k) is True for k in deny_keys)
            or str(block.get("authorized_for_disclosure", "")).lower() in {"false", "no", "0"}):
        yield _relative(path, "/input/") if path else "*"
    for key, val in block.items():
        if key in deny_keys:
            for name, entry in _rows(val):
                target = _pick(entry, "path", "file_path", "file", "filename", default=name) if isinstance(entry, dict) else name or entry
                if isinstance(target, str):
                    yield _relative(target, "/input/")
        elif key in ("policy", "permission", "disclosure_policy", "access_policy"):
            yield from _policies(val, path)
        elif key in ("permissions", "files", "materials", "documents", "file_permissions", "access_controls"):
            if isinstance(val, dict) and ("authorized_for_disclosure" in val or deny_keys.intersection(val)):
                yield from _policies(val, path)
                continue
            for name, entry in _rows(val):
                if isinstance(entry, dict):
                    yield from _policies(entry, name or path)
                elif name and entry is False:
                    yield _relative(name, "/input/")


def parse_case_workorder(input_dir):
    root = input_dir.resolve()
    errors, control, case, task = [], {}, {}, ""
    for name in ("case.json", "task.md"):
        try:
            content, digest = _read_control(root, name)
            if digest is None:
                continue
            control[name] = digest
            if name == "case.json":
                data = strict_loads(content)
                if not isinstance(data, dict):
                    raise ValueError("expected object")
                case = data
            else:
                task = content
        except (ValueError, OSError, RecursionError) as exc:
            errors.append(f"{name} invalid or inaccessible ({type(exc).__name__})")
    case_id = _pick(case, "case_id", "id", "task_id", default=root.name)
    contract = _pick(case, "output_contract", "output_schema", "result_schema", default={})
    blocks = [case] + [case[k] for k in ("workorder", "work_order", "requirements", "tasks") if isinstance(case.get(k), dict)]
    questions, searches, advisory = _questions(blocks, task, errors)
    forbidden, files, ops = set(), set(), []
    for block in blocks:
        forbidden.update(_policies(block))
        for key in ("required_files", "required_artifacts", "required_outputs"):
            for _, p in _rows(block.get(key)):
                if isinstance(p, dict):
                    p = _pick(p, "path", "output_path", "file")
                if isinstance(p, str) and p:
                    files.add(_relative(p, "/app/output/"))
        for key in ("operations", "required_operations", "recovery_operations", "repairs"):
            for _, item in _rows(block.get(key)):
                if not isinstance(item, dict) or item.get("optional") is True:
                    continue
                op = str(_pick(item, "op", "action", "operation", "type", default="")).lower().replace("-", "_")
                op = {"recover": "restore", "create_alias": "alias", "unpack": "extract_archive"}.get(op, op)
                if not op:
                    continue
                req = {"op": op}
                for field, names in {"src": ("src", "source", "source_path"), "dst": ("dst", "destination", "target_path", "target", "output_path"),
                                     "canonical": ("canonical", "canonical_target")}.items():
                    value = _pick(item, *names)
                    if isinstance(value, str):
                        req[field] = _relative(value, "/input/" if field == "src" else "/app/output/")
                q = _pick(item, "query", "question", "text")
                if op in ("search", "kb_search") and isinstance(q, str) and q.strip():
                    searches.append(dict(id=str(_pick(item, "id", "query_id", default="S"+str(len(searches)+1))),
                                         question=q.strip(), source="case.json:"+key))
                ops.append(req)
    # A quoted alias path under an explicit creation instruction is an observable obligation.
    for line in task.splitlines():
        if re.search(r"(?i)create|repair|deduplicate|restore|创建|建立|修复|生成", line) and not re.search(r"(?i)do not|never|optional|示例|禁止", line):
            for p in re.findall(r"\x60([^\x60]+\.alias\.json)\x60", line):
                dst = _relative(p, "/app/output/")
                if not any(op.get("dst") == dst for op in ops):
                    ops.append({"op": "alias", "dst": dst})
    return dict(case_id=case_id, case_json=case, case_parse_error=", ".join(errors) or None,
                control_sha256=control, output_contract=contract, task_md=task, explicit_questions=questions,
                searches=searches, required_files=sorted(files), required_operations=ops,
                advisory_md_questions=advisory, case_prohibited_paths=sorted(forbidden))


TYPES = {"array": list, "object": dict, "boolean": bool, "string": str, "null": type(None),
         "number": (int, float), "integer": int}


def _matches(value, kind):
    if isinstance(kind, list):
        return any(_matches(value, t) for t in kind)
    if kind in ("integer", "number") and isinstance(value, bool):
        return False
    if kind == "integer" and isinstance(value, float):
        return value.is_integer()
    return isinstance(kind, str) and isinstance(value, TYPES.get(kind, ()))


def _equal(a, b):
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(v, b[k]) for k, v in a.items())
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _schema(contract, warnings):
    if isinstance(contract, dict) and (isinstance(contract.get("properties"), dict)
            or isinstance(contract.get("required"), list) or contract.get("type") == "object" and set(contract) <=
            {"title", "description", "type", "additionalProperties", "minProperties", "maxProperties"}
            or set(contract) & {"$schema", "$ref", "anyOf", "oneOf", "allOf"}):
        return contract
    closed = isinstance(contract, dict) and contract.get("additionalProperties") is False
    if isinstance(contract, dict):
        contract = _pick(contract, "required_fields", "fields",
                         default={k:v for k,v in contract.items() if k != "additionalProperties"})
    props, required = {}, []
    for k, item in _rows(contract):
        if isinstance(item, dict):
            key = k if k is not None else _pick(item, "name", "key", "field")
            spec = {key: val for key, val in item.items() if key not in ("name", "key", "field")}
            if isinstance(spec.get("required"), bool):
                spec.pop("required")
        else:
            key = k if k is not None else item
            spec = {"type": item} if k is not None and isinstance(item, str) and item in TYPES else {}
        if not isinstance(key, str):
            warnings.append("Review unrecognized field descriptor")
            continue
        props[key] = spec
        if not isinstance(item, dict) or item.get("required") is not False:
            required.append(key)
    if closed:
        props.setdefault("case_id", {})
    return dict(type="object", properties=props, required=required, additionalProperties=not closed)


def validate_output_contract(result_obj, workorder):
    """Offline recursive common subset. Never retrieve external schema references."""
    errors, warnings = [], set()
    if workorder.get("case_parse_error"):
        errors.append(workorder["case_parse_error"])
    raw = workorder.get("output_contract") or {}
    if not isinstance(result_obj, dict):
        return {"pass": False, "errors": ["result.json must be an object"], "warnings": []}
    if "case_id" not in result_obj or not _equal(result_obj["case_id"], workorder.get("case_id")):
        errors.append("Missing or mismatched case_id (keep original JSON type)")
    if not raw and (not result_obj.get("status") or len(result_obj) < 3):
        errors.append("Free-form delivery needs status and substantive results")
    hints = []
    schema = _schema(raw, hints) if isinstance(raw, (dict, list)) else {}
    if not isinstance(raw, (dict, list)):
        warnings.add("Review prose contract manually")
    warnings.update(hints)

    budget = 100000

    def check(obj, spec, path, err, depth=0):
        nonlocal budget
        budget -= 1
        if budget < 0:
            raise ValueError("schema budget exhausted")
        if len(err) >= 40:
            return
        if spec is False:
            err.append(path + " forbidden by schema")
            return
        if spec is True:
            return
        if depth > 64 or not isinstance(spec, dict):
            err.append(path + " unsupported nesting or malformed schema")
            return
        unknown = set(spec) - set(("$schema $id $defs definitions $ref title description examples default type required properties "
                                   "additionalProperties items minItems maxItems minProperties maxProperties minLength maxLength "
                                   "minimum maximum uniqueItems enum const nullable oneOf anyOf allOf not").split())
        if unknown:
            warnings.add("Manual schema review needed for " + ", ".join(sorted(unknown)))
        if "$ref" in spec:
            ref = spec["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/"):
                warnings.add("External or unsupported schema reference not followed")
            else:
                target = schema
                for part in ref[2:].split("/"):
                    target = target[part.replace("~1", "/").replace("~0", "~")]
                check(obj, target, path, err, depth+1)
        if spec.get("nullable") is True and obj is None:
            return
        if "type" in spec and not _matches(obj, spec["type"]):
            err.append(f"{path} expected {spec['type']}, got {type(obj).__name__}")
            return
        if "const" in spec and not _equal(obj, spec["const"]):
            err.append(path + " const mismatch")
        if "enum" in spec and not any(_equal(obj, val) for val in spec["enum"]):
            err.append(path + " enum mismatch")
        for name in ("oneOf", "anyOf", "allOf", "not"):
            if name not in spec:
                continue
            options = [spec[name]] if name == "not" else spec[name]
            count = 0
            for sub in options:
                suberr = []
                check(obj, sub, path, suberr, depth+1)
                count += not suberr
            if not {"oneOf": count == 1, "anyOf": count > 0, "allOf": count == len(options), "not": count == 0}[name]:
                err.append(path + " violates " + name)
        if isinstance(obj, (dict, str, list)):
            term = {dict: "Properties", str: "Length", list: "Items"}[type(obj)]
            if not spec.get("min"+term, 0) <= len(obj) <= spec.get("max"+term, float("inf")):
                err.append(path + " violates size bounds")
        elif _matches(obj, "number") and not spec.get("minimum", -float("inf")) <= obj <= spec.get("maximum", float("inf")):
            err.append(path + " outside numerical bounds")
        if isinstance(obj, dict):
            required = spec.get("required", [])
            if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
                err.append(path + " malformed required list")
                return
            for k in required:
                if k not in obj:
                    err.append(path + " missing field " + k)
            for k, v in obj.items():
                props = spec.get("properties", {})
                if k not in props and ("patternProperties" in spec):
                    continue
                check(v, props.get(k, spec.get("additionalProperties", True)), path+"."+k, err, depth+1)
        elif isinstance(obj, list):
            if spec.get("uniqueItems") and any(_equal(v, other) for i, v in enumerate(obj) for other in obj[:i]):
                err.append(path + " duplicate items")
            if "items" in spec:
                for i, item in enumerate(obj):
                    check(item, spec["items"], f"{path}[{i}]", err, depth+1)

    try:
        check(result_obj, schema, "$", errors)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        errors.append("Malformed schema or unresolved local reference")
    for key in ("status", "sources", "uncertainty", "change_records"):
        if key not in result_obj and schema.get("additionalProperties") is not False:
            warnings.add("Document " + key + " in the delivery")
    return {"pass": not errors, "errors": errors, "warnings": sorted(warnings)}
