#!/usr/bin/env python3
"""Shared Native-Contract Parser & Read-Only Result Validator (v3.1).

Reusable across Bohrium Skill challenges. Design principles:
1. The hidden workorder's native `output_contract` owns `/app/output/result.json`.
2. Distinguishes JSON Schema wrappers from direct field maps (so `{"decision":"string","items":"array"}`
   never drops `items`), never stringifies descriptor dicts, and never promotes optional properties.
3. Enforces authoritative case_id matches, anti-placeholder/anti-untouched-checkpoint checks,
   nested types/enums/closed schemas, and safe native required_files paths.
4. Strictly READ-ONLY: never mutates `result.json`; reports exact JSON Pointer diagnostics.
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any, Dict, List, Optional, Tuple


WRAPPER_SCHEMA_KEYS = {
    "$schema", "$id", "title", "description", "format", "type", "version",
    "required", "required_fields", "fields", "properties", "items", "enum",
    "additionalProperties", "additional_properties", "nullable", "default",
    "examples", "notes", "comments", "minimum", "maximum", "minLength", "maxLength",
    "minItems", "maxItems", "pattern",
    "files", "artifacts", "required_files", "expected_files", "output_files", "deliverables",
    "optional_files", "optional_fields", "optional",
}

FILE_SPEC_KEYS = {
    "files", "artifacts", "required_files", "expected_files", "output_files",
    "deliverables", "optional_files",
}

CANONICAL_TYPE_WORDS = {
    "string", "str", "text", "number", "float", "double", "integer", "int",
    "boolean", "bool", "array", "list", "object", "dict", "map", "null", "none", "any",
}

PLACEHOLDER_PATTERNS = [
    re.compile(r"\bTODO\b", re.IGNORECASE),
    re.compile(r"\bFIXME\b", re.IGNORECASE),
    re.compile(r"\bTBD\b", re.IGNORECASE),
    re.compile(r"Early honest checkpoint after Step 1\b", re.IGNORECASE),
    re.compile(r"Full methodological review is in progress\b", re.IGNORECASE),
    re.compile(r"Provisional Stage 1\b", re.IGNORECASE),
    re.compile(r"Confirm in Stage 2\b", re.IGNORECASE),
    re.compile(r"awaiting Stage 2\b", re.IGNORECASE),
    re.compile(r"Pending Stage 3\b", re.IGNORECASE),
    re.compile(r"^\s*placeholder\b", re.IGNORECASE),
]


def _canonical_type(t: str) -> str:
    tl = t.strip().lower()
    mapping = {
        "str": "string",
        "text": "string",
        "int": "integer",
        "float": "number",
        "double": "number",
        "bool": "boolean",
        "list": "array",
        "dict": "object",
        "map": "object",
        "none": "null",
    }
    return mapping.get(tl, tl)


def _extract_field_name(item: Any) -> Optional[str]:
    if isinstance(item, str) and item.strip():
        return item.strip()
    if isinstance(item, dict):
        for k in ("name", "key", "field", "id"):
            v = item.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def _normalize_schema_node(node: Any) -> Dict[str, Any]:
    if not isinstance(node, dict):
        if isinstance(node, str) and node.strip().lower() in CANONICAL_TYPE_WORDS:
            return {"type": _canonical_type(node)}
        return {}
    out: Dict[str, Any] = {}
    if "type" in node:
        t = node["type"]
        if isinstance(t, list):
            out["type"] = [_canonical_type(x) for x in t if isinstance(x, str)]
        elif isinstance(t, str):
            out["type"] = _canonical_type(t)
    if node.get("nullable") is True:
        out["nullable"] = True
    if isinstance(node.get("enum"), list):
        out["enum"] = list(node["enum"])
    if isinstance(node.get("minLength"), int):
        out["minLength"] = node["minLength"]
    if isinstance(node.get("minItems"), int):
        out["minItems"] = node["minItems"]
    if "additionalProperties" in node and isinstance(node["additionalProperties"], bool):
        out["additionalProperties"] = node["additionalProperties"]
    elif "additional_properties" in node and isinstance(node["additional_properties"], bool):
        out["additionalProperties"] = node["additional_properties"]

    nested_req: List[str] = []
    for rk in ("required", "required_fields"):
        if isinstance(node.get(rk), list):
            for it in node[rk]:
                fn = _extract_field_name(it)
                if fn and fn not in nested_req:
                    nested_req.append(fn)
    nested_props: Dict[str, Dict[str, Any]] = {}
    for pk in ("properties", "fields"):
        pv = node.get(pk)
        if isinstance(pv, dict):
            for k, v in pv.items():
                nested_props[str(k)] = _normalize_schema_node(v)
        elif isinstance(pv, list):
            for it in pv:
                fn = _extract_field_name(it)
                if fn:
                    nested_props[fn] = _normalize_schema_node(it)
                    if isinstance(it, dict) and it.get("required") is True and fn not in nested_req:
                        nested_req.append(fn)
    for rk in ("required_fields", "required"):
        rv = node.get(rk)
        if isinstance(rv, list):
            for it in rv:
                if isinstance(it, dict):
                    fn = _extract_field_name(it)
                    if fn:
                        nested_props.setdefault(fn, {}).update(_normalize_schema_node(it))
    if nested_req:
        out["required"] = nested_req
    if nested_props:
        out["properties"] = nested_props
    if "items" in node and isinstance(node["items"], (dict, str)):
        out["items"] = _normalize_schema_node(node["items"])
    return out


def _clean_rel_path(raw: str) -> str:
    s = raw.strip()
    while s.startswith("./"):
        s = s[2:]
    return s


def _extract_files_spec(contract_raw: Any) -> Tuple[List[str], List[str]]:
    req_files: List[str] = []
    opt_files: List[str] = []

    def add_file(item: Any, default_required: bool) -> None:
        if isinstance(item, str) and item.strip():
            p = _clean_rel_path(item)
            target = req_files if default_required else opt_files
            if p not in target:
                target.append(p)
        elif isinstance(item, dict):
            path_val = item.get("path") or item.get("file") or item.get("filename") or item.get("name")
            if isinstance(path_val, str) and path_val.strip():
                p = _clean_rel_path(path_val)
                is_req = item.get("required", default_required)
                is_opt = item.get("optional", False)
                target = req_files if (is_req and not is_opt) else opt_files
                if p not in target:
                    target.append(p)

    if isinstance(contract_raw, dict):
        for fk in ("required_files", "expected_files", "output_files"):
            v = contract_raw.get(fk)
            if isinstance(v, list):
                for it in v:
                    add_file(it, True)
        for fk in ("files", "artifacts", "deliverables"):
            v = contract_raw.get(fk)
            if isinstance(v, list):
                for it in v:
                    add_file(it, True)
            elif isinstance(v, dict):
                for subk, subv in v.items():
                    if isinstance(subv, dict):
                        rec = dict(subv)
                        rec.setdefault("path", subk)
                        add_file(rec, True)
                    elif isinstance(subv, str):
                        add_file(subv, True)
        if isinstance(contract_raw.get("optional_files"), list):
            for it in contract_raw["optional_files"]:
                add_file(it, False)
    return req_files, opt_files


META_NON_FIELD_KEYS = {
    "$schema", "$id", "title", "description", "format", "version", "notes", "comments",
    "additionalProperties", "additional_properties",
} | FILE_SPEC_KEYS


def _is_direct_field_map(contract_raw: Dict[str, Any]) -> bool:
    """Detect direct key->type mappings like {'version':'1.0','decision':'string','items':'array'}."""
    if any(k in contract_raw for k in ("required", "required_fields", "properties", "fields", "$schema")):
        return False
    candidate_items = [(k, v) for k, v in contract_raw.items() if k not in META_NON_FIELD_KEYS]
    if not candidate_items:
        return False
    return all(
        (isinstance(v, str) and v.strip().lower() in CANONICAL_TYPE_WORDS)
        or (isinstance(v, dict) and ("type" in v or "properties" in v or "enum" in v))
        for _, v in candidate_items
    )


def parse_native_contract(input_dir: pathlib.Path) -> Dict[str, Any]:
    """Parse /input/case.json and /input/task.md into a lossless native contract spec."""
    case_json_path = input_dir / "case.json"
    task_md_path = input_dir / "task.md"
    case_data: Dict[str, Any] = {}
    case_parse_error: Optional[str] = None
    task_text = ""

    if case_json_path.is_file():
        try:
            loaded = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))
            case_data = loaded if isinstance(loaded, dict) else {"_raw_root": loaded}
        except Exception as exc:
            case_parse_error = str(exc)
    if task_md_path.is_file():
        try:
            task_text = task_md_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            task_text = ""

    case_id = None
    authoritative_case_id = False
    for k in ("case_id", "id", "task_id", "name"):
        v = case_data.get(k)
        if v is not None and str(v).strip():
            case_id = str(v).strip()
            authoritative_case_id = True
            break
    if not case_id and task_text:
        m = re.search(r"case_id[\"'`:\s=]+([A-Za-z0-9._-]+)", task_text)
        if m:
            case_id = m.group(1)
            authoritative_case_id = True
    if not case_id:
        case_id = input_dir.name or "unknown_case"

    contract_raw = (
        case_data.get("output_contract")
        or case_data.get("output_schema")
        or case_data.get("result_schema")
        or case_data.get("deliverables")
    )

    required_fields: List[str] = []
    field_specs: Dict[str, Dict[str, Any]] = {}
    additional_allowed = True

    if isinstance(contract_raw, dict):
        if contract_raw.get("additionalProperties") is False or contract_raw.get("additional_properties") is False:
            additional_allowed = False

        if _is_direct_field_map(contract_raw):
            for k, v in contract_raw.items():
                if k in META_NON_FIELD_KEYS:
                    continue
                fn = str(k)
                field_specs[fn] = _normalize_schema_node(v)
                if not (isinstance(v, dict) and (v.get("required") is False or v.get("optional") is True)):
                    if fn not in required_fields:
                        required_fields.append(fn)
        else:
            for lk in ("required_fields", "required"):
                rv = contract_raw.get(lk)
                if isinstance(rv, list):
                    for it in rv:
                        fn = _extract_field_name(it)
                        if fn:
                            if fn not in required_fields:
                                required_fields.append(fn)
                            if isinstance(it, dict):
                                field_specs.setdefault(fn, {}).update(_normalize_schema_node(it))
                            else:
                                field_specs.setdefault(fn, {})

            for dk in ("properties", "fields"):
                dv = contract_raw.get(dk)
                if isinstance(dv, dict):
                    for k, v in dv.items():
                        fn = str(k)
                        field_specs.setdefault(fn, {}).update(_normalize_schema_node(v))
                        if isinstance(v, dict) and v.get("required") is True and fn not in required_fields:
                            required_fields.append(fn)
                elif isinstance(dv, list):
                    for it in dv:
                        fn = _extract_field_name(it)
                        if fn:
                            field_specs.setdefault(fn, {}).update(_normalize_schema_node(it))
                            if isinstance(it, dict):
                                if it.get("required") is not False and it.get("optional") is not True:
                                    if fn not in required_fields:
                                        required_fields.append(fn)
                            elif fn not in required_fields:
                                required_fields.append(fn)

            has_explicit_schema_keys = any(
                k in contract_raw for k in ("required", "required_fields", "properties", "fields")
            )
            for k, v in contract_raw.items():
                if k in WRAPPER_SCHEMA_KEYS:
                    continue
                fn = str(k)
                field_specs.setdefault(fn, {}).update(_normalize_schema_node(v))
                if not has_explicit_schema_keys and fn not in required_fields:
                    required_fields.append(fn)
    elif isinstance(contract_raw, list):
        for it in contract_raw:
            fn = _extract_field_name(it)
            if fn:
                field_specs.setdefault(fn, {}).update(_normalize_schema_node(it) if isinstance(it, dict) else {})
                if not (isinstance(it, dict) and (it.get("required") is False or it.get("optional") is True)):
                    if fn not in required_fields:
                        required_fields.append(fn)

    req_files, opt_files = _extract_files_spec(contract_raw)

    return {
        "case_id": case_id,
        "authoritative_case_id": authoritative_case_id,
        "case_json_present": case_json_path.is_file(),
        "case_parse_error": case_parse_error,
        "task_md_present": task_md_path.is_file(),
        "case_json": case_data,
        "task_md_text": task_text,
        "output_contract_raw": contract_raw,
        "has_explicit_contract": contract_raw is not None,
        "required_fields": required_fields,
        "field_specs": field_specs,
        "additional_properties_allowed": additional_allowed,
        "required_files": req_files,
        "optional_files": opt_files,
    }


def _matches_type(val: Any, expected_type: Any, nullable: bool = False) -> bool:
    if val is None:
        if nullable:
            return True
        if isinstance(expected_type, list):
            return "null" in expected_type
        return expected_type == "null"
    types = expected_type if isinstance(expected_type, list) else ([expected_type] if expected_type else [])
    if not types or "any" in types:
        return True
    for t in types:
        if t == "string" and isinstance(val, str):
            return True
        if t == "boolean" and isinstance(val, bool):
            return True
        if t == "integer" and isinstance(val, int) and not isinstance(val, bool):
            return True
        if t == "number" and isinstance(val, (int, float)) and not isinstance(val, bool):
            return True
        if t == "array" and isinstance(val, list):
            return True
        if t == "object" and isinstance(val, dict):
            return True
        if t == "null" and val is None:
            return True
    return False


def _esc_ptr(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _validate_node(
    val: Any,
    spec: Dict[str, Any],
    pointer: str,
    hard_errors: List[Dict[str, Any]],
) -> None:
    expected_type = spec.get("type")
    nullable = bool(spec.get("nullable", False))
    if expected_type is not None and not _matches_type(val, expected_type, nullable=nullable):
        hard_errors.append({
            "code": "CONTRACT_TYPE_MISMATCH",
            "pointer": pointer,
            "message": f"Expected type {expected_type} (nullable={nullable}), got {type(val).__name__}.",
            "fix_hint": f"Update {pointer} to match the native contract type {expected_type}.",
        })
        return

    if val is None:
        return

    if "enum" in spec and val not in spec["enum"]:
        hard_errors.append({
            "code": "CONTRACT_ENUM_VIOLATION",
            "pointer": pointer,
            "message": f"Value {val!r} is not in allowed enum {spec['enum']}.",
            "fix_hint": f"Set {pointer} to one of {spec['enum']}.",
        })

    if isinstance(val, str) and "minLength" in spec and len(val) < spec["minLength"]:
        hard_errors.append({
            "code": "CONTRACT_MIN_LENGTH",
            "pointer": pointer,
            "message": f"String length {len(val)} < minLength {spec['minLength']}.",
            "fix_hint": f"Provide non-empty grounded content at {pointer}.",
        })

    if isinstance(val, list):
        if "minItems" in spec and len(val) < spec["minItems"]:
            hard_errors.append({
                "code": "CONTRACT_MIN_ITEMS",
                "pointer": pointer,
                "message": f"Array length {len(val)} < minItems {spec['minItems']}.",
                "fix_hint": f"Populate at least {spec['minItems']} item(s) in {pointer}.",
            })
        item_spec = spec.get("items")
        if isinstance(item_spec, dict) and item_spec:
            for idx, elem in enumerate(val):
                _validate_node(elem, item_spec, f"{pointer}/{idx}", hard_errors)

    if isinstance(val, dict):
        props = spec.get("properties") or {}
        req = spec.get("required") or []
        for rk in req:
            rptr = f"{pointer}/{_esc_ptr(rk)}"
            if rk not in val:
                hard_errors.append({
                    "code": "CONTRACT_MISSING_REQUIRED_FIELD",
                    "pointer": rptr,
                    "message": f"Missing required nested field '{rk}'.",
                    "fix_hint": f"Add required field '{rk}' at {rptr}.",
                })
            elif val[rk] is None:
                rspec = props.get(rk) or {}
                if not _matches_type(None, rspec.get("type"), nullable=bool(rspec.get("nullable", False))):
                    if rspec.get("type") is not None or not rspec.get("nullable"):
                        hard_errors.append({
                            "code": "CONTRACT_NULL_REQUIRED_FIELD",
                            "pointer": rptr,
                            "message": f"Required field '{rk}' is null but not declared nullable.",
                            "fix_hint": f"Populate grounded value for '{rk}' at {rptr}.",
                        })
        for k, v in val.items():
            kptr = f"{pointer}/{_esc_ptr(str(k))}"
            if k in props:
                _validate_node(v, props[k], kptr, hard_errors)
            elif spec.get("additionalProperties") is False:
                hard_errors.append({
                    "code": "CONTRACT_ADDITIONAL_PROPERTY_FORBIDDEN",
                    "pointer": kptr,
                    "message": f"Key '{k}' is forbidden by additionalProperties: false.",
                    "fix_hint": f"Remove extra key '{k}' from {pointer} (move internal metadata to companion artifacts).",
                })


def scan_placeholders(obj: Any, pointer: str = "") -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    if isinstance(obj, str):
        for pat in PLACEHOLDER_PATTERNS:
            if pat.search(obj):
                hits.append({
                    "code": "PLACEHOLDER_OR_TODO_REMAINING",
                    "pointer": pointer or "/",
                    "message": f"Unresolved placeholder or Step 1 checkpoint text detected: {obj[:100]!r}",
                    "fix_hint": f"Replace placeholder at {pointer or '/'} with grounded review findings.",
                })
                break
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(scan_placeholders(item, f"{pointer}/{idx}"))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            hits.extend(scan_placeholders(v, f"{pointer}/{_esc_ptr(str(k))}"))
    return hits


def validate_native_result(
    result: Any,
    contract: Dict[str, Any],
    output_dir: pathlib.Path,
    *,
    unreadable_count: int = 0,
) -> Dict[str, Any]:
    """Strictly read-only validator checking native contract compliance, files, and honesty."""
    hard_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    if not isinstance(result, dict):
        hard_errors.append({
            "code": "RESULT_NOT_OBJECT",
            "pointer": "/",
            "message": f"result.json root must be a JSON object, got {type(result).__name__}.",
            "fix_hint": "Write a valid JSON object to /app/output/result.json.",
        })
        return {"pass": False, "hard_errors": hard_errors, "warnings": warnings}

    # 1. case_id check (hard error if authoritative case_id mismatches!)
    props = contract.get("field_specs") or {}
    closed_without_case_id = (
        not contract.get("additional_properties_allowed", True)
        and "case_id" not in props
        and "case_id" not in (contract.get("required_fields") or [])
    )
    if not closed_without_case_id:
        cid = result.get("case_id")
        if cid is None or not str(cid).strip():
            hard_errors.append({
                "code": "MISSING_CASE_ID",
                "pointer": "/case_id",
                "message": "Missing or empty case_id in result.json.",
                "fix_hint": f"Set \"case_id\": {contract['case_id']!r}.",
            })
        elif str(cid).strip() != str(contract["case_id"]).strip():
            err_rec = {
                "code": "CASE_ID_MISMATCH",
                "pointer": "/case_id",
                "message": f"result.case_id={cid!r} differs from authoritative input case_id={contract['case_id']!r}.",
                "fix_hint": f"Set \"case_id\": {contract['case_id']!r} to match /input/case.json.",
            }
            if contract.get("authoritative_case_id", True):
                hard_errors.append(err_rec)
            else:
                warnings.append(err_rec)

    # 2. Native contract required fields, recursive types, and additionalProperties
    req_fields = contract.get("required_fields") or []
    for rf in req_fields:
        rptr = f"/{_esc_ptr(rf)}"
        if rf not in result:
            hard_errors.append({
                "code": "CONTRACT_MISSING_REQUIRED_FIELD",
                "pointer": rptr,
                "message": f"Missing required native output_contract field '{rf}'.",
                "fix_hint": f"Populate '{rf}' in /app/output/result.json.",
            })
        elif result[rf] is None:
            rspec = props.get(rf) or {}
            t = rspec.get("type")
            is_nullable = bool(rspec.get("nullable")) or t == "null" or (isinstance(t, list) and "null" in t)
            if not is_nullable:
                hard_errors.append({
                    "code": "CONTRACT_NULL_REQUIRED_FIELD",
                    "pointer": rptr,
                    "message": f"Required native field '{rf}' is null but not declared nullable.",
                    "fix_hint": f"Populate grounded value for '{rf}' (or check if schema allows null).",
                })

    for k, v in result.items():
        kptr = f"/{_esc_ptr(str(k))}"
        if k in props:
            _validate_node(v, props[k], kptr, hard_errors)
        elif not contract.get("additional_properties_allowed", True):
            hard_errors.append({
                "code": "CONTRACT_ADDITIONAL_PROPERTY_FORBIDDEN",
                "pointer": kptr,
                "message": f"Top-level key '{k}' is disallowed by additionalProperties: false.",
                "fix_hint": f"Remove '{k}' from result.json and store extra audit artifacts in companion files.",
            })

    # 3. Placeholder / TODO / untouched-Step-1-checkpoint guard
    hard_errors.extend(scan_placeholders(result))

    # 4. Honest status guard when unreadable/corrupt/empty input files exist
    status_val = result.get("status")
    if unreadable_count > 0 and isinstance(status_val, str) and status_val.strip().lower() == "completed":
        hard_errors.append({
            "code": "DISHONEST_COMPLETED_STATUS",
            "pointer": "/status",
            "message": f"{unreadable_count} unreadable/corrupt/scanned/empty input file(s) exist, yet status is 'completed'.",
            "fix_hint": "Set status to 'partial' (or 'blocked') and document unreadable sources in uncertainty.",
        })

    # 5. Native required output files check (with strict path-traversal protection)
    out_resolved = output_dir.resolve()
    for rel_f in contract.get("required_files") or []:
        if rel_f == "result.json":
            continue
        p_raw = pathlib.Path(rel_f)
        if p_raw.is_absolute() or ".." in p_raw.parts:
            hard_errors.append({
                "code": "UNSAFE_REQUIRED_FILE_PATH",
                "pointer": "/required_files",
                "message": f"Required file path escapes output directory: {rel_f!r}",
                "fix_hint": "Keep all deliverables strictly relative under /app/output/.",
            })
            continue
        cand = (output_dir / p_raw).resolve()
        try:
            cand.relative_to(out_resolved)
        except ValueError:
            hard_errors.append({
                "code": "UNSAFE_REQUIRED_FILE_PATH",
                "pointer": "/required_files",
                "message": f"Required file path escapes output directory: {rel_f!r}",
                "fix_hint": "Keep all deliverables strictly under /app/output/.",
            })
            continue
        if not cand.is_file() or cand.stat().st_size == 0:
            hard_errors.append({
                "code": "MISSING_NATIVE_REQUIRED_FILE",
                "pointer": f"/files/{_esc_ptr(rel_f)}",
                "message": f"Native contract requires non-empty file '/app/output/{rel_f}', which is missing or empty.",
                "fix_hint": f"Create /app/output/{rel_f} grounded in the case inputs.",
            })

    return {
        "pass": len(hard_errors) == 0,
        "hard_errors": hard_errors,
        "warnings": warnings,
    }


_SUCCESS_STATUS_WORDS = {
    "completed", "complete", "done", "ok", "pass", "passed", "success", "succeeded", "valid", "approved",
}


def _default_for_type(spec: Dict[str, Any]) -> Any:
    if spec.get("nullable") is True:
        return None
    t = spec.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else None
    if t == "string":
        if isinstance(spec.get("enum"), list) and spec["enum"]:
            for pref in ("partial", "in_progress", "pending", "incomplete", "blocked", "failed"):
                if pref in spec["enum"]:
                    return pref
            non_success = [x for x in spec["enum"] if str(x).lower() not in _SUCCESS_STATUS_WORDS]
            return non_success[0] if non_success else "partial"
        return ""
    if t == "array":
        return []
    if t == "object":
        return {}
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return 0
    return None


def _pick_honest_early_status(st_spec: Dict[str, Any]) -> str:
    enum_vals = st_spec.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "in_progress", "pending", "incomplete", "blocked", "failed"):
            if pref in enum_vals:
                return pref
        for v in enum_vals:
            if str(v).lower() not in _SUCCESS_STATUS_WORDS:
                return str(v)
        return "partial"
    return "partial"


def build_early_partial_checkpoint(
    contract: Dict[str, Any],
    *,
    sources_manifest: List[Dict[str, Any]],
    exceptions: List[Dict[str, Any]],
    note: str,
) -> Dict[str, Any]:
    """Build an honest early partial result.json that NEVER defaults to completed or collides with native types."""
    props = contract.get("field_specs") or {}
    closed = not contract.get("additional_properties_allowed", True)
    req_fields = contract.get("required_fields") or []

    early: Dict[str, Any] = {}
    if not closed or "case_id" in props or "case_id" in req_fields:
        early["case_id"] = contract["case_id"]
    if not closed or "status" in props or "status" in req_fields:
        early["status"] = _pick_honest_early_status(props.get("status") or {})

    if not closed:
        if "summary" in props and props["summary"].get("type") == "string":
            early["summary"] = note
        elif "summary" not in props:
            early["summary"] = note
        early["sources"] = [
            {"source_file": s["source_file"], "sha256": s["sha256"], "parse_status": s["parse_status"]}
            for s in sources_manifest
        ] if ("sources" not in props or props["sources"].get("type") in (None, "array")) else _default_for_type(props["sources"])
        early["uncertainty"] = [
            {"item": "early_checkpoint", "reason": note}
        ] + [
            {"item": ex.get("path", "input"), "reason": f"{ex.get('error_code')}: {ex.get('detail')}"}
            for ex in exceptions
        ] if ("uncertainty" not in props or props["uncertainty"].get("type") in (None, "array")) else _default_for_type(props["uncertainty"])
        early["change_records"] = [
            {"stage": "step1_inspect_and_index", "description": note}
        ] if ("change_records" not in props or props["change_records"].get("type") in (None, "array")) else _default_for_type(props["change_records"])

    for rf in req_fields:
        if rf not in early:
            spec = props.get(rf) or {}
            if spec.get("type") == "string":
                early[rf] = note if rf in ("summary", "executive_summary", "notes") else "TODO"
            else:
                early[rf] = _default_for_type(spec)
    return early
