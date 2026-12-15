"""Read-only workorder adapters. Coordinates are addresses in the unmodified source."""
import csv
import io
import json
import re
import hashlib
import subprocess
import zipfile
from decimal import Decimal, getcontext
from pathlib import Path
from xml.etree import ElementTree as ET

getcontext().prec = 64


def invalid(value):
    raise ValueError("Invalid JSON constant " + value)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def loads(s):
    return json.loads(s, parse_float=Decimal, parse_constant=invalid, object_pairs_hook=unique)


def dump(obj, indent=None, level=0):
    # Decimal JSON numbers, never round-trip via binary float.
    if isinstance(obj, Decimal):
        if not obj.is_finite() or abs(obj.adjusted()) > 4096:
            raise ValueError("Number out of range")
        return format(obj, 'f')
    if isinstance(obj, (dict, tuple, list)):
        left, right = "{}" if isinstance(obj, dict) else "[]"
        if not obj:
            return left + right
        pad = "\n" + " " * (level * indent) if indent else ""
        inner = pad + " " * indent if indent else ""
        if isinstance(obj, dict):
            items = (dump(str(k)) + (": " if indent else ":") + dump(v, indent, level+1)
                     for k, v in obj.items())
        else:
            items = (dump(v, indent, level+1) for v in obj)
        return left + inner + ("," + inner).join(items) + pad + right
    return json.dumps(obj, ensure_ascii=False, allow_nan=False)


def read(path):
    return loads(path.read_text(encoding="utf-8-sig"))


def many(x):
    return x if isinstance(x, list) else ([] if x is None else [x])


def first(d, names, default=None):
    return next((d[k] for k in names.split() if k in d and d[k] not in (None, "")), default)


def pointer(path):
    return "".join("/" + str(x).replace("~", "~0").replace("/", "~1") for x in path)


def leaves(obj, path=()):
    if isinstance(obj, (dict, list)) and obj:
        for k, v in (obj.items() if isinstance(obj, dict) else enumerate(obj)):
            yield from leaves(v, path + (k,))
    else:
        yield path, obj


def scalar(s):
    s = s.strip()
    try:
        return loads(s)
    except ValueError:
        return s.strip("'").strip()


def yaml_subset(text):
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        root, stack = {}, []
        for line in text.splitlines():
            if not line.strip() or line.strip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            while stack and stack[-1][0] >= indent:
                stack.pop()
            k, sep, v = line.strip().partition(":")
            if not sep or k.startswith("-"):
                raise ValueError("YAML sequence needs PyYAML")
            dest = stack[-1][1] if stack else root
            dest[k] = scalar(v) if v.strip() else {}
            stack.append((indent, dest[k]))
        return root


def office(path):
    with zipfile.ZipFile(path) as z:
        if path.suffix.lower() == ".docx":
            for i, p in enumerate(ET.fromstring(z.read("word/document.xml")).iterfind(".//{*}p"), 1):
                yield "paragraph:%d" % i, "".join(n.text or "" for n in p.iterfind(".//{*}t")), {}
            return
        strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            strings = ["".join(t.itertext()) for t in ET.fromstring(z.read("xl/sharedStrings.xml"))]
        for name in sorted(z.namelist()):
            if not re.fullmatch(r"xl/worksheets/sheet\d+.xml", name):
                continue
            keys = {}
            for row in ET.fromstring(z.read(name)).iterfind(".//{*}row"):
                values = {}
                for c in row.findall("{*}c"):
                    col = re.sub(r"\d+", "", c.get("r"))
                    v = c.findtext("{*}v", "".join(c.itertext()))
                    values[col] = strings[int(v)] if c.get("t") == "s" else v
                data = {keys[k]: v for k, v in values.items() if k in keys}
                yield name + ":row:" + row.get("r"), dump(values), data
                if not keys:
                    keys = {k: str(v).lower().strip() for k, v in values.items()}


def passages(path, raw, warnings):
    ext = path.suffix.lower()
    if ext == ".pdf":
        if not raw.startswith(b"%PDF"):
            raise ValueError("invalid PDF header")
        txt = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True,
                             check=True, timeout=30).stdout.decode("utf8")
        for pg, page in enumerate(txt.rstrip("\f").split("\f"), 1):
            if not page.strip():
                warnings.append(f"{path.name} p{pg} blank or image-only, inspect visually")
            for i, line in enumerate(page.splitlines(), 1):
                yield f"page:{pg}:line:{i}", line, {}
    elif ext in (".xlsx", ".docx"):
        yield from office(path)
    elif ext in (".csv", ".tsv"):
        txt = raw.decode("utf-8-sig")
        rows = csv.reader(io.StringIO(txt, newline=""), delimiter="\t" if ext == ".tsv" else ",")
        lines = txt.splitlines()
        keys, start = [], 0
        for row in rows:
            if not row:
                start = rows.line_num
                continue
            data = dict(zip(keys, (x.strip() for x in row)))
            yield "row:%d" % (start + 1), "\n".join(lines[start:rows.line_num]), data
            if not keys:
                keys = [x.strip().lower() for x in row]
            start = rows.line_num
    else:
        lines = raw.decode("utf-8-sig").splitlines()
        keys = []
        for i, line in enumerate(lines, 1):
            cols = [c.strip() for c in line.strip().strip("|").split("|")]
            data = {}
            if len(cols) == 1:
                keys = []
            elif i < len(lines) and re.fullmatch(r"[\s|:-]+", lines[i]) and "|" in lines[i]:
                keys = [c.lower() for c in cols]
            elif keys and not re.fullmatch(r"[\s|:-]+", line):
                data = dict(zip(keys, cols))
            yield f"line:{i}", line, data


def name(d):
    return str(first(d, "item name resource equipment instrument reagent material parameter param id", "")).strip()


def role(path, declared):
    if path in ("case.json", "task.md"):
        return "workorder"
    hint = str(declared.get(path, "")).lower()
    if hint:
        if re.search("paper|reference|literature|scientific", hint):
            return "reference"
        if re.search("candidate|plan_document|^plan$", hint):
            return "candidate"
        if re.search("organizer|contract|pricing|booking|resource|domain", hint):
            return "organizer"
        return "reference"
    token = re.sub(r"[\W_]+", " ", path.lower())
    if re.search(r"\b(papers?|articles?|references?|literature|examples?|source|study|appendix)\b|论文|文献", token):
        return "reference"
    if re.search(r"\b(plans?|proposals?|candidates?|variant|protocol|version|v)\d*\b|候选|方案", token):
        return "candidate"
    if path.lower().endswith((".md", ".pdf", ".docx", ".txt")):
        allowed = r"\b(organizer|contracts?|facility catalog|facility rates)\b|组织方|合同"
    else:
        allowed = r"\b(organizer|contracts?|inventory|facility|catalog|prices?|pricing|rates|resources?|equipment|materials?|bookings?|calendar|domains?|limits|availability|constraints|approvals|supply|reservations|windows)\b|合同|报价|库存|预约|参数域"
    return "organizer" if re.search(allowed, token) else "reference"


PLAN_KEYS = "candidate_plans plans versioned_plans plan_versions proposals variants".split()
SECTIONS = {
    "pricing": "pricing prices rates unit_prices price_list price_contract cost_table",
    "resources": "resources inventory resource_contract resource_inventory",
    "equipment": "equipment instruments",
    "materials": "materials reagents",
    "parameter_domains": "parameter_domains finite_parameter_domains parameter_bounds parameter_constraints allowed_parameters",
    "existing_bookings": "bookings existing_bookings reservations booking_calendar equipment_bookings",
    "booking_windows": "booking_windows windows equipment_windows available_windows",
    "sample_supply": "sample_supply samples available_samples sample_constraints sample_inventory",
    "budget_cap": "budget_cap max_budget budget_limit total_budget budget",
    "deadline_days": "deadline_days max_days max_duration_days project_window_days",
    "deadline_hours": "deadline_hours max_hours",
    "start_date": "start_date project_start_date",
    "deadline_date": "deadline_date end_date project_deadline",
    "approvals": "approvals approval ethics",
    "recommendation_policy": "recommendation_policy recommendation_rule selection_policy",
}
SINGLE = "currency ethics_requirements safety_requirements revision_options resource_options revision_domains attrition_method required_parameters".split()
NEST = "contracts constraints organizer_contracts prospective_contracts lab_constraints scenario facility workorder catalog booking_contract budget_contract schedule_contract resource_profile environment".split()


def fields(line):
    m = re.match(r"^\s*(?:[-*#> ]+)?([\w ]+?)\**\s*[:=：]\**\s*(.+?)\s*$", line)
    if m:
        yield m[1].lower().replace(" ", "_"), scalar(m[2])
    for k, rx in [("budget_cap", r"(?:budget(?: cap| limit)?|预算(?:上限)?)\s*(?:[≤:=]|up to|of|is|不超过)?\s*(?:CNY|USD|￥|\$)?\s*(\d+(?:\.\d+)?)"),
                  ("deadline_days", r"(?:deadline|within|工期|限期)\s*(?:[≤:=]|of|is|不超过)?\s*(\d+(?:\.\d+)?)\s*(?:days?|天)")]:
        match = re.search(rx, line, re.I)
        if match:
            yield k, scalar(match[1])


class Intake:
    def __init__(self, root):
        self.root = Path(root)
        self.case = read(self.root / "case.json")
        self.facts, self.refs, self.index, self.plans = {}, {}, {}, []
        self.files, self.conflicts, self.warnings, self.errors = [], [], [], []
        self.references = []
        self.declared = dict(self.case.get("file_roles") or {})
        for doc in many(self.case.get("files")):
            if isinstance(doc, dict):
                self.declared[first(doc, "path file source_file")] = doc.get("role", "")
        for k in PLAN_KEYS + ["plan_files", "contract_files", "reference_files"]:
            arr = self.case.get(k, [])
            for x in (arr.values() if isinstance(arr, dict) else many(arr)):
                path = first(x, "path file source_file") if isinstance(x, dict) else x
                if isinstance(path, str):
                    self.declared[path] = {"contract_files": "organizer", "reference_files": "reference"}.get(k, "candidate")
        paths = sorted(self.root.rglob("*"), key=lambda p: (p.name != "case.json", p.name != "task.md", str(p)))
        for path in paths:
            rel = path.relative_to(self.root).as_posix()
            if path.is_symlink():
                self.errors.append("unread symlink " + rel)
                continue
            if not path.is_file():
                continue
            r = role(rel, self.declared)
            raw = path.read_bytes()
            self.files.append(dict(source_file=rel, role=r, sha256=hashlib.sha256(raw).hexdigest()))
            try:
                self.ingest(path, rel, r, raw)
            except Exception as exc:
                if rel == "case.json":
                    raise
                self.errors.append(rel + ": " + str(exc))
        for path in self.declared:
            if path and not any(f["source_file"] == path for f in self.files):
                self.errors.append("missing file " + path)
        for section, key, value, ref in self.references:
            old = self.facts.get(section, {}).get(key)
            if old is not None and str(old) != str(value):
                self.conflicts.append(dict(field=section + "/" + key, kept=old, ignored=value,
                                           ignored_reason="non-binding historical/paper reference ignored in favor of organizer contract",
                                           evidence_ids=[self.refs[(section, key)][0], ref]))
        self.plans.sort(key=lambda p: p["order"])
        if not self.plans:
            self.errors.append("No readable candidate plan")

    def index_one(self, rel, coord, value, r):
        key = "E%d" % (len(self.index) + 1)
        self.index[key] = dict(evidence_id=key, source_file=rel, original_coordinate=coord,
                               quote_or_value=value, authority=r, claim_id=key,
                               conclusion="indexed source", limitation="No independent verification of source claims")
        return key

    def put(self, path, value, ref, r):
        if value in ("", None):
            return
        if r == "reference":
            if len(path) == 2:
                self.references.append((*path, value, ref[0] if ref else None))
            return
        dest = self.facts if len(path) == 1 else self.facts.setdefault(path[0], {})
        k = path[-1]
        if k in dest and str(dest[k]) != str(value):
            self.conflicts.append(dict(field="/".join(path), kept=dest[k], ignored=value,
                                       reason="competing constraints, verify precedence",
                                       evidence_ids=self.refs[path] + ref))
            return
        dest[k] = value
        self.refs.setdefault(path, []).extend(ref)

    def contract(self, data, get, r, prefix=()):
        if not isinstance(data, dict):
            return
        for key, value in data.items():
            p = prefix + (key,)
            section = next((k for k, names in SECTIONS.items() if key in names.split()), key)
            if key in NEST or (key in ("resources", "bookings") and isinstance(value, dict) and
                               any(x in value for x in ("equipment", "materials", "pricing", "windows", "existing_bookings"))):
                self.contract(value, get, r, p)
            elif section in ("existing_bookings", "booking_windows"):
                pairs = value.items() if isinstance(value, dict) else enumerate(many(value))
                for idx, rows in pairs:
                    for b in many(rows):
                        if isinstance(b, dict) and r != "reference":
                            a = self.facts.setdefault(section, [])
                            self.refs[section, len(a)] = get(p + (idx,))
                            a.append(dict(b, equipment=name(b) or str(idx)))
            elif section in ("pricing", "resources", "equipment", "materials", "parameter_domains"):
                pairs = value.items() if isinstance(value, dict) else enumerate(many(value))
                for idx, v in pairs:
                    n = str(idx) if isinstance(idx, str) else name(v) if isinstance(v, dict) else str(v)
                    if not n:
                        continue
                    refs = get(p + (idx,)) or get(p)
                    if section == "parameter_domains":
                        self.put((section, n), v if isinstance(v, dict) else {"allowed_values": v}, refs, r)
                        continue
                    rate = first(v, "hourly_rate unit_price price rate cost_per_unit") if isinstance(v, dict) else v if section == "pricing" else None
                    if rate is not None:
                        self.put(("pricing", n), rate, refs, r)
                    if section != "pricing" or (isinstance(v, dict) and first(v, "status available availability hourly_rate") is not None):
                        spec = v if isinstance(v, dict) else {"status": v}
                        self.put(("resources" if section == "pricing" else section, n), spec, refs, r)
            elif section in SECTIONS or section in SINGLE:
                if section == "budget_cap" and isinstance(value, dict):
                    value = first(value, "amount max limit value")
                self.put((section,), value, get(p), r)
                if section == "approvals" and isinstance(value, dict) and self.facts.get(section) == value:
                    for version in value:
                        self.refs[section, version] = get(p + (version,))

    def add_plan(self, obj, rel, paths, prefix=()):
        if not isinstance(obj, dict):
            self.errors.append("unstructured plan " + rel)
            return
        i = len(self.plans) + 1
        pid = str(first(obj, "plan_id id", Path(rel).stem if rel != "case.json" else f"plan_v{i}"))
        tag = str(first(obj, "version version_tag plan_version version_order", pid))
        # Compare dotted versions component by component, preserving intake order on ties.
        numbers = re.findall(r"\d+(?:\.\d+)*", str(obj.get("version_order", tag)))
        order = tuple(map(int, numbers[-1].split("."))) if numbers else (i,)
        key = rel + "#" + pointer(prefix) + "@" + tag + ":" + str(i)
        self.plans.append(dict(plan_id=pid, version=tag, order=order, version_key=key,
                               source_file=rel, data=obj, refs=paths))

    def ingest(self, path, rel, r, raw):
        if path.suffix.lower() in (".md", ".txt") and rel not in self.declared and r == "organizer":
            title = raw[:500].decode("utf-8", errors="ignore").splitlines()
            if title and re.search(r"paper|reference|example|literature|article|论文|文献", title[0], re.I):
                r = self.files[-1]["role"] = "reference"
        if path.suffix.lower() in (".json", ".yaml", ".yml"):
            obj = loads(raw.decode("utf-8-sig")) if path.suffix.lower() == ".json" else yaml_subset(raw.decode())
            if rel not in self.declared and r == "reference" and isinstance(obj, dict) and "plan_id" in obj and not re.search("paper|reference", rel, re.I):
                r = self.files[-1]["role"] = "candidate"
            paths = {}
            for p, value in leaves(obj):
                kind = "candidate" if r == "workorder" and p and p[0] in PLAN_KEYS else r
                if r == "workorder" and p and p[0] in ("organizer_contracts", "prospective_contracts", "contracts", "pricing", "resources", "equipment", "materials", "parameter_domains", "existing_bookings", "booking_windows"):
                    kind = "organizer"
                eid = self.index_one(rel, pointer(p), value, kind)
                for j in range(1, len(p) + 1):
                    paths.setdefault(p[:j], []).append(eid)
            if r != "candidate":
                if isinstance(obj, list):
                    for i, row in enumerate(obj):
                        self.table(row, paths[(i,)], r, rel)
                else:
                    self.contract(obj, lambda p: paths.get(p, []), r)
            group = next((k for k in PLAN_KEYS if isinstance(obj, dict) and k in obj), None)
            if group and r in ("workorder", "candidate"):
                seq = obj[group]
                for i, item in (seq.items() if isinstance(seq, dict) else enumerate(many(seq))):
                    if isinstance(item, str) or (isinstance(item, dict) and first(item, "path file source_file") and not any(k in item for k in ("cost_items", "steps", "samples", "parameters"))):
                        continue
                    sub = {p[2:]: ids for p, ids in paths.items() if p[:2] == (group, i)}
                    if isinstance(i, str) and isinstance(item, dict):
                        item = dict({"plan_id": i}, **item)
                    self.add_plan(item, rel, sub, (group, i))
            elif r == "candidate" or rel == "case.json" and isinstance(obj, dict) and "plan_id" in obj:
                if isinstance(obj, list):
                    for i, item in enumerate(obj):
                        self.add_plan(item, rel, {p[1:]: ids for p, ids in paths.items() if p[0] == i}, (i,))
                else:
                    self.add_plan(obj, rel, paths)
            return
        obj, paths, body = {}, {}, []
        before = len(self.index)
        for coord, line, row in passages(path, raw, self.warnings):
            if not line.strip():
                continue
            if r == "workorder" and rel == "task.md" and "output_contract" not in self.case:
                for k, v in fields(line):
                    if k == "output_contract" and isinstance(v, (dict, list)):
                        self.case["output_contract"] = v
            eid = self.index_one(rel, coord, line, r)
            if r == "candidate":
                if row and "plan_id" in row and any(k in row for k in ("steps", "samples", "cost_items", "hypothesis")):
                    self.add_plan({k: scalar(v) for k, v in row.items() if v}, rel, {(k,): [eid] for k in row}, (coord,))
                    continue
                body.append(line)
                paths.setdefault(("prose",), []).append(eid)
                for k, v in fields(line):
                    obj[k] = v
                    paths[(k,)] = [eid]
                if row:
                    sec = next((s for s, keys in [("cost_items", ("qty", "quantity")), ("steps", ("step_id", "duration_hours")),
                                                   ("bookings", ("start",)), ("parameters", ("parameter",))] if any(k in row for k in keys)), None)
                    if sec:
                        paths.setdefault((sec,), []).append(eid)
                        obj.setdefault(sec, []).append(row)
            else:
                if row:
                    self.table(row, [eid], r, rel)
                if r in ("workorder", "organizer"):
                    self.contract(dict(fields(line)), lambda p: [eid], r)
        if r == "candidate" and body and not any(p["source_file"] == rel for p in self.plans):
            obj["prose"] = "\n".join(body)
            self.add_plan(obj, rel, paths)
        if before == len(self.index):
            self.errors.append("no readable content " + rel)

    def table(self, row, refs, r, rel):
        if not isinstance(row, dict):
            return
        n = name(row)
        if not n:
            return
        if any(k in row for k in ("allowed_values", "min", "max", "min_value", "max_value")):
            self.put(("parameter_domains", n), row, refs, r)
        if first(row, "start start_time") is not None:
            sec = "booking_windows" if first(row, "kind status type") in ("available", "window", "open") or "windows" in rel else "existing_bookings"
            self.contract({sec: [row]}, lambda p: refs, r)
        price = first(row, "hourly_rate unit_price price rate")
        if price is not None:
            self.put(("pricing", n), price, refs, r)
        if first(row, "status available availability hourly_rate") is not None and "start" not in row:
            section = {"material": "materials", "reagent": "materials", "equipment": "equipment"}.get(first(row, "kind type"), "resources")
            self.put((section, n), row, refs, r)

