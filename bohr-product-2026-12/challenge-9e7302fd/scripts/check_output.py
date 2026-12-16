#!/usr/bin/env python3
"""Optional read-only review of native result.json. No rewriting or grading."""
import argparse
import json
import math
from pathlib import Path
import re
import sys
import unicodedata

sys.dont_write_bytecode = True
import source_reader as reader


def problem(path, code, message):
    return {"path": path, "code": code, "message": message}


def child(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def kind(x):
    if isinstance(x, float) and x.is_integer():
        return "integer"
    return {str: "string", dict: "object", list: "array", bool: "boolean",
            int: "integer", float: "number", type(None): "null"}[type(x)]


def equal(x, y):
    if kind(x) != kind(y):
        return False
    if isinstance(x, dict):
        return x.keys() == y.keys() and all(equal(x[k], y[k]) for k in x)
    if isinstance(x, list):
        return len(x) == len(y) and all(map(equal, x, y))
    return x == y


def validate(x, s, path=""):
    if isinstance(s, bool):
        return [] if s else [problem(path, "forbidden", "Value prohibited by schema")]
    issues = []

    def warn(code, msg):
        issues.append(problem(path, code, msg))

    t = s.get("type")
    types = t if isinstance(t, list) else [t]
    if t and kind(x) not in types and not (kind(x) == "integer" and "number" in types):
        warn("type", f"Expected {t}, got {kind(x)}")
    if "enum" in s and not any(equal(x, opt) for opt in s["enum"]):
        warn("enum", f"Use a permitted value from {s['enum']}")
    if "const" in s and not equal(x, s["const"]):
        warn("const", f"Expected {s['const']!r}")
    for op in ("anyOf", "oneOf", "allOf"):
        if op in s:
            errors = [validate(x, sub, path) for sub in s[op]]
            n = errors.count([])
            if op == "allOf":
                for group in errors:
                    issues.extend(group)
            elif not n or (op == "oneOf" and n != 1):
                hint = min(errors, key=len)[:1] if errors and not n else []
                warn(op, f"{n} alternatives match. Check {op}. {hint or ''}")
    if isinstance(x, dict):
        for key in s.get("required", []):
            if key not in x:
                issues.append(problem(child(path, key), "required", "Missing required field"))
        props = s.get("properties", {})
        for key, value in x.items():
            sub = props.get(key, s.get("additionalProperties", True))
            if key not in props and sub is False:
                issues.append(problem(child(path, key), "additionalProperties", "Unexpected field"))
            else:
                issues.extend(validate(value, sub, child(path, key)))
    elif isinstance(x, list):
        for i, value in enumerate(x):
            issues.extend(validate(value, s.get("items", True), child(path, i)))
    if isinstance(x, (list, str)):
        unit = "Items" if isinstance(x, list) else "Length"
        if len(x) < s.get("min" + unit, 0):
            warn("min" + unit, "Too short")
        if len(x) > s.get("max" + unit, math.inf):
            warn("max" + unit, "Too long")
    if kind(x) in ("number", "integer"):
        if not s.get("minimum", -math.inf) <= x <= s.get("maximum", math.inf):
            warn("range", "Check numeric bounds")
    return issues


def load(path):
    if path.is_symlink():
        raise ValueError(f"Refusing symlink {path.name}")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError(f"Duplicate key in {path.name}")
        return result

    def finite(s):
        x = float(s)
        if not math.isfinite(x):
            raise ValueError(f"Non-finite number in {path.name}")
        return x
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique,
                      parse_float=finite, parse_constant=finite)


def contract(root):
    case = load(root / "case.json")
    if "case_id" not in case or case["case_id"] is None:
        raise ValueError("Missing case_id in case.json")
    s = case.get("output_contract")
    if isinstance(s, dict):
        for key in ("result.json", "result_schema", "schema"):
            if isinstance(s.get(key), dict) and not ("properties" in s or "type" in s):
                s = s[key]
        if "required_fields" in s and "required" not in s:
            s = dict(s)
            s["required"] = s.pop("required_fields")
    elif s is None or s in ("", "free", "freeform", "free-form", "无固定格式"):
        s = {}
    elif not isinstance(s, bool):
        # Do not mistake prose constraints for permission to invent field names.
        s = {"manual output_contract": s}
    return case["case_id"], s


def unsupported(s):
    if isinstance(s, bool):
        return set()
    extra = set(s) - set(("type enum const required properties additionalProperties items "
                         "anyOf oneOf allOf minimum maximum minItems maxItems minLength maxLength "
                         "title description $comment $schema examples default").split())
    for key in ("items", "additionalProperties"):
        if key in s:
            extra.update(unsupported(s[key]))
    for sub in s.get("properties", {}).values():
        extra.update(unsupported(sub))
    for key in ("anyOf", "oneOf", "allOf"):
        for sub in s.get(key, []):
            extra.update(unsupported(sub))
    return extra


def first(d, keys):
    if isinstance(d, dict):
        for key in keys.split():
            if key in d and d[key] is not None:
                return d[key]


def numeric(x):
    try:
        return float(x) if not isinstance(x, bool) else None
    except (TypeError, ValueError, OverflowError):
        return None


def methods(text):
    patterns = {"Fisher": r"fisher|费[舍雪]尔", "Pearson": r"pearson|皮尔[逊森]",
                "Welch": r"welch", "paired t": r"(?<!un)\bpaired[ -]t|配对\s*t",
                "Yates": r"yates|耶茨"}
    return {name for name, pat in patterns.items() if re.search(pat, text, re.I)}


def logic(d, path, evidence):
    issues = []

    def warn(code, msg):
        issues.append(problem(path, code, msg))

    tag = first(d, "finding_type classification type verdict category judgment")
    gap = first(d, "evidence_status reporting_status basis status")
    if tag == "confirmed_error" and (
            d.get("reported") is False or re.search(
                r"unreported|not[_ ]reported|未报告|未提供", str(gap) + " " + evidence, re.I)):
        warn("missing_evidence", "Separate non-reporting from demonstrated error. Cite independent proof.")
    method = first(d, "method test test_method statistical_method method_name")
    if first(d, "recomputed recalculated") or d.get("status") in ("recomputed", "recalculated"):
        if not method or not first(d, "tail tails sidedness alternative sides"):
            warn("calculation", "State the calculation method and applicable tail or explain applicability.")
    ci = first(d, "ci confidence_interval ci95")
    if not isinstance(ci, list):
        ci = ci if isinstance(ci, dict) else d
        ci = [first(ci, "ci_low ci_lower lower low"), first(ci, "ci_high ci_upper upper high")]
    est = numeric(first(d, "estimate point_estimate effect OR HR RR or hr rr"))
    if len(ci) == 2 and est is not None and not first(d, "explanation rationale ci_note"):
        lo, hi = map(numeric, ci)
        if lo is not None and hi is not None and not lo <= est <= hi:
            warn("ci", "Estimate outside stated CI. Check scale, group and bounds or explain.")
    if not evidence:
        return issues
    claimed = methods(str(first(d, "reported_method") or method))
    quoted = methods(evidence)
    if len(quoted) == 1 and claimed and claimed.isdisjoint(quoted):
        warn("method", f"Method differs from cited {next(iter(quoted))}. Distinguish reanalysis.")
    group = first(d, "population analysis_set")
    labels = re.findall(r"(?:population|analysis set|分析集)\s*[:=：]\s*([\w-]+)", evidence, re.I)
    if isinstance(group, str) and re.fullmatch(r"[\w-]+", group) and len(set(labels)) == 1:
        if group.casefold() != labels[0].casefold():
            warn("population", f"Check analysis population against quoted {labels[0]}.")
    number = r"(\d*\.?\d+(?:e[+-]?\d+)?)"
    for code, keys, label in [
            ("raw_p", "raw_p p_raw unadjusted_p p_unadjusted",
             r"(?:(?:\braw|\bunadjusted|未校正|校正前|原始)[ _-]*p|p[ _-]*(?:raw|unadjusted))"),
            ("adjusted_p", "adjusted_p p_adjusted adj_p p_adj corrected_p",
             r"(?:(?:\badjusted|\bcorrected|\bbonferroni|校正后|调整后)[ _-]*p|p[ _-]*(?:adjusted|adj))"),
            ("denominator", "denominator total_n n", r"(?:\bN|denominator|分母)")]:
        x = numeric(first(d, keys))
        if x is None:
            continue
        hits = re.findall(label + r"\s*[:=：]\s*" + number, evidence, re.I)
        if code == "denominator":
            hits.extend(re.findall(r"(?<![\d/])\d+\s*/\s*(\d+)(?![\d/])", evidence))
        if len(set(hits)) == 1:
            value = hits[0]
            # A printed p-value is rounded. Allow half a unit in its last decimal.
            mant, _, power = value.lower().partition("e")
            tol = 0 if code == "denominator" else .5 * 10.**(int(power or 0) - len(mant.partition(".")[2]))
            if abs(x - float(value)) > tol + 1e-12:
                warn(code, f"Compare {x} with quoted {value}. Check population and adjustment.")
    return issues


SOURCES = "source_file source_path filename file source document"
QUOTES = "quote quotation original_quote verbatim excerpt source_quote quoted_text original_text 原文 引文"


def normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def audit(root, result):
    issues, files = [], {}

    def locate(name, q, d, path):
        if not isinstance(name, str) or not name or not q.strip():
            issues.append(problem(path, "citation", "Supply source file and a non-empty verbatim clause."))
            return False
        name = name.removeprefix("/input/")
        if name not in files:
            files[name] = reader.read_file(root, name)
        f = files[name]
        page = d.get("page")
        location = str(d.get("location", ""))
        start = first(d, "line_start line")
        end = d.get("line_end", start)
        span = re.fullmatch(r"L(\d+)(?:-L?(\d+))?", location)
        if span:
            start, end = int(span[1]), int(span[2] or span[1])
        records = []
        exact = re.fullmatch(r"Para \d+|Table \d+ R\d+ C\d+|Page \d+|.+![A-Z]+\d+", location)
        for i, r in enumerate(f["records"], 1):
            if exact and location != r["location"]:
                continue
            if page is not None and str(r.get("page")) != str(page):
                continue
            if isinstance(start, int) and isinstance(end, int):
                if "lines" in r:
                    records.extend(r["lines"][start-1:end])
                    continue
                if r.get("line_end", i) < start or r.get("line_start", i) > end:
                    continue
            if "pointer" in d and d["pointer"] != r.get("pointer"):
                continue
            if "cell" in d and d["cell"] not in (r.get("cell"), r["location"]):
                continue
            if "sheet" in d and d["sheet"] != r.get("sheet"):
                continue
            records.append(r["text"])
        if normal(q) not in normal("\n".join(records)):
            issues.append(problem(path, "quote", f"Check clause and location in {name} ({f['status']})."))
            return False
        return True

    def visit(x, path="", source=None):
        quotes = []
        if isinstance(x, list):
            for i, item in enumerate(x):
                quotes.extend(visit(item, child(path, i), source))
        elif isinstance(x, dict):
            meta = dict(x)
            for name in ("location", "source"):
                if isinstance(x.get(name), dict):
                    meta.pop(name, None)
                    meta.update(x[name])
            src = first(meta, SOURCES + " path") or source
            for key, value in x.items():
                p = child(path, key)
                if key in QUOTES.split() + ["quotes"]:
                    for i, q in enumerate(value if isinstance(value, list) else [value]):
                        if isinstance(q, str) and locate(src, q, meta, child(p, i) if isinstance(value, list) else p):
                            quotes.append(q)
                if isinstance(value, (dict, list)):
                    nested = visit(value, p, src)
                    if key in ("evidence", "citation", "citations", "source", "quotes", "references"):
                        quotes.extend(nested)
            try:
                issues.extend(logic(x, path, " ".join(quotes)))
            except (ValueError, ArithmeticError) as exc:
                issues.append(problem(path, "incomplete_check", str(exc)))
        return quotes

    visit(result)
    return issues


HELP = """Checks case_id and JSON Schema subset (required, type, enum, const, properties,
additionalProperties, items, anyOf/oneOf/allOf, basic bounds), quoted clauses
and common contradictions. JSON status ok/warnings, warnings[{path (JSON
Pointer), code, message}]. No edits. Exit 0, or 1 with --strict and warnings.
Example: python3 /skills/weekly-skill/scripts/check_output.py --strict
See SKILL.md for optional evidence keys and limits. No warning does not prove correctness."""


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, default=Path("/input"), help="case.json and sources (/input)")
    parser.add_argument("--output", type=Path, default=Path("/app/output"), help="result.json directory (/app/output)")
    parser.add_argument("--strict", action="store_true", help="return 1 on warnings")
    args = parser.parse_args()
    issues = []
    try:
        cid, schema = contract(args.input)
        result = load(args.output / "result.json")
        if not isinstance(result, dict) or not equal(result.get("case_id"), cid):
            issues.append(problem("/case_id", "case_id", "Copy original case_id and its type."))
        extra = unsupported(schema)
        if extra:
            issues.append(problem("", "schema", f"Check unsupported keys manually: {sorted(extra)}"))
        issues.extend(validate(result, schema))
        issues.extend(audit(args.input, result))
    except Exception as exc:
        issues.append(problem("", "incomplete_check", str(exc)))
    print(json.dumps({"status": "warnings" if issues else "ok", "warnings": issues}, ensure_ascii=False))
    return int(args.strict and bool(issues))


if __name__ == "__main__":
    sys.exit(main())
