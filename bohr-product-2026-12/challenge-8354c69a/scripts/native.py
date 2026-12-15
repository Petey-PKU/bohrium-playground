"""Recursive workorder projection and local JSON Schema diagnostics."""
from decimal import Decimal
import json
import math
import re

TYPES = {"integer": int, "number": (int, float), "string": str, "object": dict,
         "array": list, "null": type(None), "boolean": bool}


def schema(raw):
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, list):
        raw = {"required_fields": raw}
    if isinstance(raw, str):
        return {"type": raw} if raw in TYPES else {}
    if not isinstance(raw, dict):
        return {}
    for k in ("schema", "result_schema", "json_schema", "result.json", "result_json"):
        if isinstance(raw.get(k), dict) and "properties" not in raw:
            return schema(raw[k])
    s = dict(raw)
    props = {k:schema(v) for k,v in s.get("properties", {}).items()}
    req = []
    for field in ("fields", "required_fields", "required"):
        items = s.get(field, [])
        if isinstance(items, dict):
            items = [dict(schema(v), name=k) for k,v in items.items()]
        if isinstance(items, str):
            items = [items]
        if not isinstance(items, list):
            continue
        for d in items:
            if isinstance(d, str):
                d = {"name":d}
            if not isinstance(d, dict):
                continue
            key = d.get("name", d.get("field", d.get("key")))
            if key:
                if d.get("required") is not False:
                    req.append(key)
                if field != "required" or "properties" not in raw and "additionalProperties" not in raw:
                    child = {k:v for k,v in d.items() if k not in ("name","field","key")
                             and not (k == "required" and isinstance(v,bool))}
                    if child or key not in props:
                        props[key] = schema(child)
    if req or props or "properties" in s:
        s.update(properties=props, required=list(dict.fromkeys(req)))
    for k in ("items", "additionalProperties", "contains", "not", "if", "then", "else", "propertyNames"):
        if k in s:
            s[k] = schema(s[k])
    for k in ("anyOf","oneOf","allOf","prefixItems"):
        if k in s:
            s[k] = [schema(x) for x in s[k]]
    return s


def resolve(s, root):
    seen = set()
    while isinstance(s, dict) and "$ref" in s:
        ref = s["$ref"]
        if ref in seen or not (ref == "#" or ref.startswith("#/")):
            raise ValueError("unresolvable schema reference " + ref)
        seen.add(ref)
        obj = root
        for token in ref.split("/")[1:]:
            key = token.replace("~1","/").replace("~0","~")
            obj = obj[int(key)] if isinstance(obj,list) else obj[key]
        rest = {k:v for k,v in s.items() if k != "$ref"}
        s = {"allOf":[obj,rest]} if rest else obj
    return s


def typed(v, typ):
    if typ in ("integer","number"):
        return type(v) in (int,float) and (typ=="number" or int(v)==v)
    return typ in TYPES and isinstance(v,TYPES[typ])


def equal(a,b):
    if isinstance(a, (int,float)) and isinstance(b, (int,float)):
        return a == b and isinstance(a,bool) == isinstance(b,bool)
    if type(a) is not type(b):
        return False
    if isinstance(a,dict):
        return a.keys()==b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a,list):
        return len(a)==len(b) and all(equal(i,j) for i,j in zip(a,b))
    return a == b


def children(s, key):
    sub = [v for k,v in s.get("properties",{}).items() if k == key]
    sub += [v for pattern,v in s.get("patternProperties",{}).items() if re.search(pattern,key)]
    return sub or [s.get("additionalProperties",True)]


def item_schema(s,i):
    prefix = s.get("prefixItems",[])
    return prefix[i] if i<len(prefix) else s.get("items",True)


def errors(x, s, root=None, path="$"):
    root = s if root is None else root
    s = resolve(s,root)
    if isinstance(s,bool):
        return [] if s else [path+" forbidden"]
    issues = []
    def test(ok, reason):
        if not ok:
            issues.append(path+" "+reason)
    def sub(v,t,k=""):
        return errors(v,t,root,path+k)
    types = s.get("type",[])
    if types and not any(typed(x,t) for t in ([types] if isinstance(types,str) else types)):
        return [path+" expected "+str(types)]
    if "const" in s:
        test(equal(x,s["const"]), "const")
    if "enum" in s:
        test(any(equal(x,v) for v in s["enum"]), "enum")
    for t in s.get("allOf",[]):
        issues.extend(sub(x,t))
    for k in ("anyOf","oneOf"):
        if k in s:
            n = sum(not sub(x,t) for t in s[k])
            test(n == 1 if k=="oneOf" else n>0, k+" matched "+str(n))
    if "not" in s:
        test(sub(x,s["not"]), "violates not")
    if "if" in s:
        issues.extend(sub(x,s.get("else" if sub(x,s["if"]) else "then",True)))
    if isinstance(x,dict):
        test(s.get("minProperties",0)<=len(x)<=s.get("maxProperties",len(x)), "property count")
        for k in s.get("required",[]):
            test(k in x, "missing "+k)
        for k,v in x.items():
            if "propertyNames" in s:
                issues.extend(sub(k,s["propertyNames"],"."+k))
            for t in children(s,k):
                issues.extend(sub(v,t,"."+k))
            for dep in s.get("dependentRequired",{}).get(k,[]):
                test(dep in x,"missing "+dep)
            if k in s.get("dependentSchemas",{}):
                issues.extend(sub(x,s["dependentSchemas"][k]))
    elif isinstance(x,list):
        test(s.get("minItems",0)<=len(x)<=s.get("maxItems",len(x)), "array length")
        for i,v in enumerate(x):
            issues.extend(sub(v,item_schema(s,i),f"[{i}]"))
        if s.get("uniqueItems"):
            test(all(not equal(x[i],x[j]) for i in range(len(x)) for j in range(i)), "duplicate items")
        if "contains" in s:
            n = sum(not sub(v,s["contains"]) for v in x)
            test(s.get("minContains",1)<=n<=s.get("maxContains",len(x)), "contains")
    elif isinstance(x,str):
        test(s.get("minLength",0)<=len(x)<=s.get("maxLength",len(x)), "string length")
        if "pattern" in s:
            test(re.search(s["pattern"],x), "pattern")
    elif type(x) in (int,float):
        test(s.get("minimum",-math.inf)<=x<=s.get("maximum", math.inf), "bounds")
        test(s.get("exclusiveMinimum",-math.inf)<x<s.get("exclusiveMaximum",math.inf), "exclusive bounds")
        if "multipleOf" in s:
            test(not Decimal(str(x)) % Decimal(str(s["multipleOf"])), "multipleOf")
    return issues


ALIASES = {
    "case_id":"case case_key identifier workorder_id input_id",
    "status":"state run_status completion_status",
    "anomalies":"alerts findings deviations outliers flags exceptions anomaly_points anomaly_records issues",
    "trends":"patterns trend_summary trend_records",
    "reconciliation":"comparisons discrepancies paper_comparison crosswalk reconciliations reconciled_claims",
    "candidate_causes":"explanations hypotheses possible_causes",
    "verification_steps":"checks verification_actions", "followup_experiments":"next_experiments followups",
    "uncertainty":"limitations caveats unknowns uncertainties",
    "original_coordinate":"coordinate location locator cell address physical_location raw_coordinate where",
    "source_file":"file filename source raw_file", "kind":"type anomaly_type category issue_type",
    "specimen_id":"sample sample_id specimen subject", "observed":"value observed_value raw_value measurement",
    "deviation":"delta magnitude difference", "baseline":"reference control comparator baseline_median",
    "threshold":"threshold_used criterion rule", "check":"action next_action verification_action",
    "claim_id":"finding_id anomaly_id issue_id", "calculation_id":"calc_id calc",
    "claimed":"paper_value reported_value", "summary":"description narrative finding detail",
    "paired_comparisons":"paired_split_comparisons", "runs":"folds split_results"
}


def translated(k, data):
    if k in data:
        return data[k]
    for name, names in ALIASES.items():
        if name in data and k in names.split():
            return data[name]
    if k in ("paper_coordinate","paper_location") and "paper" in data:
        return data["paper"]["original_coordinate"]
    if k in ("row","physical_row") and "original_coordinate" in data:
        m = re.search(r"(\d+)$", data["original_coordinate"])
        if m:
            return int(m[1])
    raise KeyError(k)


def project(v,s,root=None,context=None,ancestors=()):
    root = s if root is None else root
    s = resolve(s,root)
    if isinstance(s,bool):
        return v
    if "allOf" in s:
        parts = s["allOf"]
        # Project open components before applying closed restrictions.
        for t in sorted(parts,key=lambda t:isinstance(t,dict) and t.get("additionalProperties") is False):
            v = project(v,t,root,context)
    for method in ("oneOf","anyOf"):
        if method in s:
            for t in s[method]:
                candidate = project(v,t,root,context)
                if not errors(candidate,t,root):
                    v = candidate
                    break
    if "if" in s:
        v = project(v,s.get("else" if errors(v,s["if"],root) else "then",True),root,context)
    if s.get("type") == "string" and v is not None and not isinstance(v,str):
        if isinstance(v,dict) and isinstance(v.get("summary"),str):
            return v["summary"]
        return json.dumps(v,ensure_ascii=False,sort_keys=True)
    if isinstance(v,list):
        return [project(x,item_schema(s,i),root) for i,x in enumerate(v)]
    if isinstance(v,dict):
        data = dict(v)
        for k,t in s.get("properties",{}).items():
            if k not in data:
                try:
                    data[k] = translated(k,v)
                except KeyError:
                    if context:
                        try:
                            data[k] = translated(k,context)
                        except KeyError:
                            pass
                    if k not in data and k in s.get("required",[]):
                        child = resolve(t,root)
                        if isinstance(child,dict) and child.get("properties") and id(child) not in ancestors and child is not s:
                            data[k] = {}
        result = {}
        for k,x in data.items():
            subs = children(s,k)
            if False not in subs:
                for t in subs:
                    x = project(x,t,root,(context or v) if k not in v else None,ancestors+(id(s),))
                result[k] = x
        return result
    if isinstance(v,str) and s.get("type") in ("integer","number"):
        try:
            n = float(v)
            if math.isfinite(n):
                return int(n) if n.is_integer() else n
        except ValueError:
            pass
    return v
