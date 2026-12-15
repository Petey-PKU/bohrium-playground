"""Native workorder schema normalization, projection and diagnostics."""
from decimal import Decimal
from inputs import first, many, dump
from science import num

TYPES = {"object": dict, "array": list, "string": str, "number": (int, Decimal, float),
         "integer": int, "boolean": bool, "null": type(None)}


def normalize(raw):
    if isinstance(raw, list):
        raw = {"fields": raw, "type": "object"}
    if isinstance(raw, str):
        return {"type": raw} if raw in TYPES else {}
    if not isinstance(raw, dict):
        return {}
    for k in ("schema", "json_schema", "result_schema", "result.json", "result_json"):
        if k in raw and isinstance(raw[k], dict):
            return normalize(raw[k])
    s = dict(raw)
    required, properties = [], {}
    for k in ("properties", "fields", "required_fields", "required"):
        items = raw.get(k)
        if isinstance(items, bool) or items is None:
            continue
        if isinstance(items, dict):
            items = [dict({"name": n}, **(v if isinstance(v, dict) else normalize(v))) for n, v in items.items()]
        for d in many(items):
            if isinstance(d, str):
                d = {"name": d}
            if not isinstance(d, dict):
                continue
            n = first(d, "name field key field_name")
            if not n:
                continue
            if (k != "properties" and d.get("required") is not False) or d.get("required") is True:
                required.append(n)
            child = {key: v for key, v in d.items() if key not in ("name", "field", "field_name", "key") and not (key == "required" and isinstance(v, bool))}
            if child or k in ("properties", "fields"):
                properties[n] = dict(properties.get(n, {}), **normalize(child))
    if properties or required or "properties" in s or "fields" in s:
        s.setdefault("type", "object")
        s["required"] = list(dict.fromkeys(required))
        if "properties" not in raw:
            for field in required:
                properties.setdefault(field, {})
        s["properties"] = properties
    if "items" in s:
        s.setdefault("type", "array")
        s["items"] = normalize(s["items"])
    if isinstance(s.get("additionalProperties"), dict):
        s["additionalProperties"] = normalize(s["additionalProperties"])
    return s


def matches(v, t):
    return t in TYPES and isinstance(v, TYPES[t]) and not (t in ("integer", "number") and isinstance(v, bool))


def problems(v, s, path="$"):
    issues = []
    types = many(s.get("type"))
    if types and not any(matches(v, t) for t in types):
        return [path + " expected " + dump(types)]
    if "enum" in s and dump(v) not in [dump(x) for x in s["enum"]]:
        issues.append(path + " outside enum " + dump(s["enum"]))
    if "const" in s and dump(v) != dump(s["const"]):
        issues.append(path + " violates const")
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                issues.append(path + "." + k + " required")
        for k, child in v.items():
            sub = s.get("properties", {}).get(k, s.get("additionalProperties", True))
            if sub is False:
                issues.append(path + "." + k + " undeclared")
            elif isinstance(sub, dict):
                issues.extend(problems(child, sub, path + "." + k))
    elif isinstance(v, list):
        for i, item in enumerate(v):
            issues.extend(problems(item, s.get("items", {}), path + "[%d]" % i))
        if not s.get("minItems", 0) <= len(v) <= s.get("maxItems", len(v)):
            issues.append(path + " invalid length")
    elif isinstance(v, str) and len(v) < s.get("minLength", 0):
        issues.append(path + " too short")
    return issues


def merge(old, new):
    if isinstance(old, dict) and isinstance(new, dict):
        merged = old.copy()
        for k, v in new.items():
            recomputed = k in ("arithmetic", "changes", "capacity", "evidence", "blockers", "conditions", "counterfactual",
                                "remaining_gaps", "remaining_blockers", "missing_required_info", "domain_checks")
            merged[k] = merge(old[k], v) if k in old and not recomputed else v
        return merged
    if isinstance(old, list) and isinstance(new, list) and new and all(isinstance(x, dict) for x in new + old):
        def previous(i, x):
            for k in ("version_key", "plan_id", "domain", "claim_id"):
                if k in x:
                    rows = [r for r in old if r.get(k) == x[k]]
                    if len(rows) == 1:
                        return rows[0]
            return old[i] if i < len(old) else {}
        return [merge(previous(i, x), x) for i, x in enumerate(new)]
    return new


def project(v, s):
    types = many(s.get("type"))
    if isinstance(v, dict):
        properties = s.get("properties", {})
        extra = s.get("additionalProperties", True)
        return {k: project(x, properties.get(k, extra if isinstance(extra, dict) else {}))
                for k, x in v.items() if k in properties or extra is not False}
    if isinstance(v, list):
        return [project(x, s.get("items", {})) for x in v]
    if types == ["string"] and type(v) in (int, Decimal):
        return dump(v)
    if "integer" in types and num(v) is not None and int(num(v)) == num(v):
        return int(num(v))
    if "number" in types and isinstance(v, str) and num(v) is not None:
        return num(v)
    return v


def render(core, custom, s):
    data = dict(core)
    props = s.get("properties", {})
    # Keep potentially thousands of full trial records in the ledger only.
    items = props.get("plan_audits", {}).get("items", {})
    if "counterfactual" not in items.get("properties", {}):
        data["plan_audits"] = [{k:v for k,v in a.items() if k != "counterfactual"} for a in core["plan_audits"]]
    summary = {k: core[k] for k in ("overall_verdict", "recommended_plan_id", "conditions", "version_transition")}
    for key in dict.fromkeys([*props, *s.get("required", [])]):
        if key in ("decisions", "versions", "plan_reviews", "verdicts", "plans") and props.get(key, {}).get("type", "array") == "array":
            item = props.get(key, {}).get("items", {})
            if item.get("type", "object") == "object":
                data[key] = data["plan_audits"]
        if key in ("verdict_summary", "summary"):
            if props.get(key, {}).get("type") == "string":
                data[key] = summary["overall_verdict"] if key == "verdict_summary" else custom.get(key, summary["overall_verdict"])
            else:
                data[key] = summary
        if key == "version_transition" and props.get(key, {}).get("type") == "string":
            data[key] = " -> ".join(p["verdict"] for p in core["plan_audits"])
    return project(merge(custom, data), s)

