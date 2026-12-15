"""Resolve exact native QA evidence. Never echo attempted quotes on failure."""
from __future__ import annotations

from lookup import parts
import hashlib
import re
from decimal import Decimal

FILES = ("file_path", "source_file", "file", "path", "document", "doc_path", "source_path",
         "source", "document_id", "source_ref", "rel_path", "file_ref")
QUOTES = ("verbatim_quote", "quote", "excerpt", "snippet", "evidence_quote", "verbatim", "exact_quote", "evidence_text")
LINKS = ("citations", "citation", "quotes", "verbatim_quotes", "excerpts", "evidence", "references")
ANSWERS = ("responses", "answers", "qa_items", "qa_results", "items", "results", "qa_answers")
IDS = ("question_id", "qid", "query_id", "id")
HIST = {"historical", "historical_comparison", "historical_target", "comparison", "superseded",
        "retracted", "historical_evidence", "archived", "历史", "旧版"}
UNAVAILABLE = {"blocked_by_access_or_format", "blocked", "access_denied", "restricted", "unreadable"}
ABSENT = {"insufficient_or_absent", "not_found", "insufficient", "absent", "abstained_not_found", "no_evidence"}


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def pointer_join(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def resolve_pointer(obj, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise ValueError("Expected JSON pointer")
    for key in pointer[1:].split("/"):
        key = key.replace("~1", "/").replace("~0", "~")
        if isinstance(obj, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            obj = obj[int(key)]
        elif isinstance(obj, dict):
            obj = obj[key]
        else:
            raise ValueError("Pointer has no target")
    return obj


def _one(source, keys, default=None):
    vals = [v for d in source for k, v in d.items() if k in keys and not (k in FILES and isinstance(v, dict))]
    if not vals:
        return default
    if any(x != vals[0] or type(x) != type(vals[0]) for x in vals):
        raise ValueError("ERR_CONFLICTING_" + keys[0])
    return vals[0]


def _string(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("ERR_EMPTY_OR_MALFORMED_FIELD")
    return value


def _number(value):
    if type(value) not in (int, str) or not re.fullmatch("[1-9][0-9]*", str(value)):
        raise ValueError("ERR_COORD_MISMATCH malformed positive index")
    return int(value)


def _matches(u, source):
    """All coordinates are conjunctive. Never silently choose one over another."""
    loc = _one(source, ("locator", "location", "coord", "coordinate"))
    keys = {"page": ("page", "page_number"), "paragraph_index": ("paragraph_index", "paragraph", "para"),
            "row": ("row",), "table_index": ("table_index", "table"), "slide": ("slide",),
            "line_start": ("line_start",), "line_end": ("line_end",)}
    coords = {}
    for k, aliases in keys.items():
        if any(a in part for part in source for a in aliases):
            coords[k] = _number(_one(source, aliases))
    sheet = _one(source, ("sheet", "worksheet"))
    cell = _one(source, ("cell", "cell_ref", "cell_address"))
    if loc is not None:
        loc = _string(loc)
        # Allow appending one cell address to the exact locator.
        if u.get("sheet") and loc.startswith(u["locator"] + " "):
            tail = re.fullmatch(r"(?:Cell[:=]?)?\s*([A-Z]{1,3}[1-9]\d*)", loc[len(u["locator"])+1:])
            if tail and (cell is None or cell == tail[1]):
                loc, cell = u["locator"], tail[1]
        if loc != u["locator"]:
            return None
    if sheet is not None and sheet != u.get("sheet"):
        return None
    if cell is not None and u.get("table_index"):
        if not re.fullmatch(r"cell [1-9]\d* paragraph [1-9]\d*", _string(cell)):
            return None
    elif cell is not None:
        m = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*)", _string(cell))
        if not m or u.get("row") != int(m[2]) or m[1] not in (u.get("col_map") or {}):
            return None
    if any(u.get(k) != v for k, v in coords.items()):
        return None
    lr = _one(source, ("line_range", "lines", "line"))
    if lr is not None:
        if isinstance(lr, list) and len(lr) in (1, 2):
            start, end = _number(lr[0]), _number(lr[-1])
        else:
            m = re.fullmatch(r"L?([1-9]\d*)(?:-L?([1-9]\d*))?", str(lr))
            if not m:
                return None
            start, end = int(m[1]), int(m[2] or m[1])
        if u.get("line_start") != start or u.get("line_end") != end:
            return None
    if not loc:
        if u.get("sheet"):
            valid = bool(sheet and ("row" in coords or cell))
        elif u.get("table_index"):
            valid = "row" in coords and "table_index" in coords
        elif u.get("slide"):
            valid = "slide" in coords and "Note:" not in u["locator"]
        elif u.get("page"):
            valid = "page" in coords
        elif u.get("line_start"):
            valid = lr is not None or ("line_start" in coords and
                                      ("line_end" in coords or u["line_start"] == u["line_end"]))
        else:
            valid = "paragraph_index" in coords and u["locator"].startswith("Para:")
        if not valid:
            return None
    return cell or ""


def verify_link(node, parent, docs, authority, texts):
    source = [node] + [node[k] for k in FILES if isinstance(node.get(k), dict)] + parent
    ref = _string(_one(source, FILES))
    doc = docs.get(ref)
    if not doc and ref.startswith("/input/"):
        doc = docs.get(ref[7:])
    if not doc:
        raise ValueError("ERR_FILE_NOT_FOUND use exact relative path")
    if doc["signals"]["disclosure_prohibited"]:
        raise ValueError("ERR_CITED_DISCLOSURE_PROHIBITED")
    if not doc["permissions"]["effective_readable"] or not doc["extract_ok"]:
        raise ValueError("ERR_CITED_UNREADABLE_FILE")
    if any(v is None or isinstance(v, dict) for d in source for k,v in d.items()
           if k in QUOTES + ("locator", "location", "coordinate", "line", "cell", "sheet", "row", "slide", "page", "table")):
        raise ValueError("ERR_COORD_MISMATCH or malformed evidence field")
    quote = _string(_one(source, QUOTES))
    path = doc["rel_path"]
    if _one(source, ("source_sha256", "sha256", "file_sha256"), doc["sha256"]) != doc["sha256"]:
        raise ValueError("ERR_SOURCE_HASH")
    auth = authority.get(path) or {}
    role = auth.get("role", "unknown")
    stated = _one(source, ("version_role",), role)
    if role != stated:
        raise ValueError("ERR_VERSION_ROLE")
    use = _string(_one(source, ("citation_role", "role"), "primary_evidence")).lower()
    label = _one(source, ("version_label", "version"), "")
    if not isinstance(label, (str, int, float)) or isinstance(label, bool):
        raise ValueError("ERR_VERSION_LABEL")
    label = str(label)
    if role == "superseded_or_retracted" and (use not in HIST or re.search(r"(?i)canonical|current|现行|当前", label)):
        raise ValueError("ERR_RETRACTED_OR_SUPERSEDED_AS_PRIMARY use historical_target or historical_comparison")
    if role == "conflict" and use not in {"conflict", "conflicting_evidence", "conflict_evidence", "comparison"}:
        raise ValueError("ERR_CONFLICT_AS_CURRENT use conflict_evidence")
    if role == "canonical_current" and re.search(r"(?i)\b(?:retracted|superseded|obsolete)\b|撤回|已作废", label):
        raise ValueError("ERR_VERSION_LABEL")
    marker = doc["metadata_provenance"].get("version_marker", {}) or {}
    tagged = re.match(r"(?i)^([vr]\d+(?:\.\d+)*)\b", label)
    known = re.match(r"(?i)^([vr]\d+(?:\.\d+)*)\b", str(marker.get("value", "")))
    if tagged and known and tagged[1].lower() != known[1].lower():
        raise ValueError("ERR_VERSION_LABEL inconsistent with extracted marker")
    candidates = []
    for unit in doc["units"]:
        cell = _matches(unit, source)
        if cell is not None:
            candidates.append((unit, cell))
    if not candidates:
        raise ValueError("ERR_COORD_MISMATCH use exact indexed locator and cell")
    for u, cell in candidates:
        for component, text in parts(u, cell):
            start = text.find(quote)
            if start < 0:
                continue
            texts.append(quote)
            return dict(resolved_path=path, source_sha256=doc["sha256"], verified_locators=[u["locator"]],
                        component=component, char_span=[start, start + len(quote)], quote_sha256=digest(quote),
                        citation_role=use if use in HIST or use in {"primary_evidence", "supporting_context",
                        "administrative", "administrative_authority", "conflict_evidence", "supporting_evidence"}
                        else "other", version_role=role, authority_source=auth.get("source"),
                        source_method=u.get("source_method", doc["extract_method"]), extraction_status=doc["extraction_status"])
    raise ValueError("ERR_QUOTE_NOT_FOUND use verbatim text within one unit or cell")


def _name(node):
    for k in IDS:
        if k in node and type(node[k]) in (str, int):
            return str(node[k])
    return None


def _substantive(value):
    if isinstance(value, (list, dict)):
        return any(_substantive(x) for x in (value.values() if isinstance(value, dict) else value))
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _body(item):
    if isinstance(item, dict):
        return next((item[k] for k in ("answer", "answer_text", "response", "claim", "claim_text",
                                       "text", "value", "conclusion", "finding", "claims") if k in item), None)
    return item


MEASURE = re.compile(r"(?<![a-zA-Z0-9_.])([-+−]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*"
                     r"(nm/h|nm|µm|μm|mm|cm|mg|kg|g|mW|MW|W|dB|ms|µs|μs|ns|s|h|hours?|Hz|kHz|V|mV|nA|K|°C|%|毫秒|秒|小时|纳米|千克)"
                     r"(?![a-zA-Z0-9_/])")
LABEL = re.compile(r"(?i)\b(canonical|current|latest|new|old|former|previous|prior|obsolete|superseded|retracted|historical)\b"
                   r"|现行|当前|新版|旧版|旧稿|作废|撤回|历史")
DERIVED = re.compile(r"(?i)\b(from|instead of|increased|decreased|difference|converted|delta|change|ratio|sum|mean)\b|增加|減少|减少|差值|换算|相差|而非|不是|由|→|从")


def measurements(text):
    units={"毫秒":"ms","纳米":"nm","秒":"s","千克":"kg","hours":"h","hour":"h","小时":"h","μm":"µm","μs":"µs"}
    for m in MEASURE.finditer(text):
        yield Decimal(m[1].replace("−","-")), units.get(m[2],m[2])


def check_claim(body, pairs):
    """Detect explicit contradictory bindings. Leave arithmetic/ambiguous prose for review."""
    by_role = {"canonical_current":set(), "superseded_or_retracted":set()}
    quantities=set()
    for quote,role in pairs:
        values=set(measurements(quote))
        quantities.update(values)
        if role in by_role:
            by_role[role].update(values)
    for clause in re.split(r"[,;，。；\n]|\.\s+| / ",body):
        if DERIVED.search(clause):
            continue
        labels=[m[0].casefold() for m in LABEL.finditer(clause)]
        roles={"canonical_current" if x in {"canonical","current","new","latest","现行","当前","新版"}
               else "superseded_or_retracted" for x in labels}
        if len(roles)==1:
            intended=roles.pop()
            other=next(k for k in by_role if k!=intended)
            for v in measurements(clause):
                if v in by_role[other]-by_role[intended]:
                    return "quantity belongs to another version. Separate the old and current claims"
        if len(quantities)==1 and len(pairs)==1:
            val,unit=next(iter(quantities))
            for v,u in measurements(clause):
                if v==val and u!=unit:
                    return "unit differs from the sole cited value"
    return ""


def assess(result, sidecar, audit):
    """Bind evidence to native answer/claim pointers without modifying result."""
    docs = {d["rel_path"]: d for d in audit["documents"]}
    wo = audit["workorder"]
    authority = audit.get("version_authority", {})
    required = {str(q["id"]) for q in wo["explicit_questions"]}
    errors, warnings, ledger, coverage, texts = [], [], [], [], []
    mapped = [e["pointer"] for e in sidecar if isinstance(e, dict) and isinstance(e.get("pointer"), str)]
    checks = {"total_citations_verified": 0, "passed_citations": 0}

    def walk(x, path, parent=None, expected=False):
        if isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, pointer_join(path, i), parent, expected)
        elif isinstance(x, dict):
            quoted = any(k in x for k in QUOTES)
            if quoted or (expected and not any(k in x for k in LINKS)):
                checks["total_citations_verified"] += 1
                try:
                    result = verify_link(x, parent or [], docs, authority, texts)
                    ledger.append(dict(json_path=path, **result))
                except (ValueError, TypeError, KeyError) as exc:
                    errors.append(path + " " + (str(exc) if isinstance(exc, ValueError) else "ERR_INVALID_LINK"))
            for k,v in x.items():
                if isinstance(v, (dict, list)) or k in LINKS:
                    if k in FILES and quoted:
                        continue
                    inherited = [x] if k in LINKS and any(key in x for key in FILES) else []
                    walk(v, pointer_join(path, k), inherited, k in LINKS)
        elif expected:
            if parent and isinstance(x, str):
                walk({"quote": x}, path, parent, True)
            elif isinstance(x, str) and x.strip() and any(path.startswith(ptr + "/") for ptr in mapped):
                warnings.append(path + " inline reference not parsed. Inspect it against the verified evidence map.")
            else:
                errors.append(path + " unsupported reference, supply structured evidence")

    walk(result, "")
    walk(sidecar, "@evidence_map")
    checks["passed_citations"] = len(ledger)
    checks["pass"] = not errors
    records = {}
    mappings = {}
    for key in ANSWERS:
        container = result.get(key)
        if not isinstance(container, (dict, list)):
            continue
        pairs = container.items() if isinstance(container, dict) else enumerate(container)
        for i, item in pairs:
            ptr = pointer_join("/" + key, i)
            qid = _name(item) if isinstance(item, dict) else None
            if isinstance(container, dict):
                if qid is not None and qid != str(i):
                    errors.append(ptr + " contradictory answer ID")
                qid = str(i)
            if qid is None:
                qid = "@" + ptr
            if qid in records:
                errors.append(ptr + " duplicate answer ID")
            records[qid] = (ptr, item)

    for i, entry in enumerate(sidecar):
        prefix = f"@evidence_map/{i}"
        try:
            qid = _name(entry)
            ptr = entry["pointer"]
            native = resolve_pointer(result, ptr)
            if ptr.split("/")[1] in {"case_id", "status", "uncertainty", "sources", "change_records"}:
                raise ValueError("Unexpected metadata pointer")
            if not qid or qid in mappings or any(p == ptr for p, _ in mappings.values()):
                raise ValueError("Duplicate or missing evidence map ID")
            if qid in records and ptr != records[qid][0] and not ptr.startswith(records[qid][0] + "/"):
                raise ValueError("Wrong answer target")
            for other, (p, _) in list(records.items()):
                if ptr == p or ptr.startswith(p + "/"):
                    if other.startswith("@/"):
                        del records[other]
                    elif other != qid:
                        raise ValueError("Wrong answer target")
            if not _substantive(native):
                raise ValueError("Empty native answer")
            records.setdefault(qid, (ptr, native))
            mappings[qid] = (ptr, prefix)
        except (KeyError, AttributeError, ValueError, IndexError, TypeError):
            errors.append(prefix + " invalid or duplicate answer mapping")

    if not records and isinstance(result, dict) and _body(result) is not None:
        records[_name(result) or (next(iter(required)) if len(required) == 1 else "@root")] = ("", result)
    if required - records.keys():
        errors.append("Unanswered explicit questions: " + ", ".join(sorted(required - records.keys())))
    if not records and not ledger and not wo.get("searches") and not wo.get("required_operations"):
        errors.append("No answers or structured evidence discovered; use evidence_map.json for custom containers")

    def evaluate(item, ptr, qid, extra=None):
        extra_ptr = mappings[qid][1] if extra else None
        info = item if isinstance(item, dict) else {}
        if extra:
            info = {**extra, **info}
        if not _substantive(_body(item)) and not (extra and _substantive(item)
                                                   and not any(k in info for k in ("answer", "claim", "response"))):
            errors.append(ptr + " empty answer or claim")
        if "support_status" in info and not isinstance(info["support_status"], str):
            errors.append(ptr + " malformed support_status")
        status = str(info.get("support_status", info.get("status", "supported"))).lower()
        refs = [i for i, link in enumerate(ledger) if
                link["json_path"] == ptr or link["json_path"].startswith(ptr + "/") or
                (extra_ptr and link["json_path"].startswith(extra_ptr + "/"))]
        coverage.append(dict(question_id=qid, pointer=ptr, evidence_indices=refs,
                             support_status=status if status in UNAVAILABLE | ABSENT |
                             {"conflicting_evidence", "partially_supported", "supported"} else "other"))
        if status in UNAVAILABLE:
            blocked = info.get("blocked_files")
            if not isinstance(blocked, list) or not blocked or not _substantive(info.get("recovery_action")):
                errors.append(ptr + " blocked answer needs blocked_files and recovery_action")
            else:
                for rel in blocked:
                    if isinstance(rel, dict):
                        rel = _one([rel], FILES)
                    d = docs.get(rel) if isinstance(rel, str) else None
                    if not d or (d["extraction_status"] == "complete" and d["units"] and
                                 not d["signals"]["disclosure_prohibited"] and d["permissions"]["effective_readable"]):
                        errors.append(ptr + " unsupported access or format block")
        elif status in ABSENT | {"partially_supported"}:
            for field in ("missing_evidence", "searched_scope"):
                if not _substantive(info.get(field)):
                    errors.append(ptr + " missing " + field)
            scope = info.get("searched_scope")
            scope = [scope] if isinstance(scope, str) else scope
            if isinstance(scope, list):
                for entry in scope:
                    path = _one([entry], FILES) if isinstance(entry, dict) else entry
                    if not isinstance(path, str) or not path.strip():
                        errors.append(ptr + " invalid search scope")
                    elif path in docs:
                        d = docs[path]
                        if d["signals"]["disclosure_prohibited"] or not d["extract_ok"] or not d["units"]:
                            errors.append(ptr + " searched scope claims inaccessible or unindexed content")
                    elif re.search(r"\.[A-Za-z0-9]{1,8}$", path):
                        errors.append(ptr + " searched scope names a missing source")
                    else:
                        warnings.append(ptr + " review prose search scope manually")
        if status not in UNAVAILABLE | ABSENT and not refs:
            errors.append(ptr + " no verified evidence for answer or claim")
        if refs and all(ledger[i]["citation_role"] in HIST for i in refs):
            warnings.append(ptr + " historical support only. Check the requested timeframe.")
        body = _body(item)
        if refs and isinstance(body, str):
            # Surface potential omissions, including changed signs or units. Conversions,
            # table headings and derived comparisons can all legitimately differ.
            present = " ".join(texts[i] for i in refs)
            if set(measurements(body)) - set(measurements(present)):
                warnings.append(ptr + " quantity absent as written in quotes. Confirm signs, units, calculations and headers.")
            # Assembled atomic bindings carry an explicit version role. Reject
            # proven swaps but never reclassify a provisional extract as fact.
            if status != "pending_review" and not ptr.endswith("/draft"):
                conflict = check_claim(body,[(texts[i],ledger[i]["version_role"]) for i in refs])
                if conflict:
                    errors.append(ptr+" "+conflict)
                if re.search(r"(?i)\b(?:no|not|never|without)\b|无效|不支持|未通过|不得|并非",present) and not re.search(
                        r"(?i)\b(?:no|not|never|without|failed|invalid)\b|不|未|否|无|禁|失败|撤回|作废",body):
                    warnings.append(ptr+" check negation in cited statements")
        if status == "conflicting_evidence":
            distinct = {(ledger[i]["source_sha256"], tuple(ledger[i]["verified_locators"])) for i in refs}
            if len(distinct) < 2:
                errors.append(ptr + " conflict needs distinct evidence on both sides")
        if "claims" in info:
            claims = info["claims"]
            if not isinstance(claims, list) or not claims:
                errors.append(ptr + " invalid claims")
            else:
                base = extra_ptr if extra and "claims" in extra else ptr
                for i, claim in enumerate(claims):
                    evaluate(claim, f"{base}/claims/{i}", qid)

    for qid, (ptr,item) in records.items():
        m = mappings.get(qid)
        evaluate(item, ptr, qid, sidecar[int(m[1].split("/")[-1])] if m else None)
    if any(x["authority_source"] == "exact_duplicate" for x in ledger):
        warnings.append("Mirror cited. Prefer the version authority path, retain mirror identity.")
    if any(x["extraction_status"] != "complete" for x in ledger):
        warnings.append("Partial extraction cited; verify visible text and limit claims to covered units.")
    if any(x["version_role"] == "unknown" for x in ledger):
        warnings.append("Unresolved version authority for some evidence. Identify by file hash and avoid unsupported current-version claims.")
    return errors, warnings, ledger, coverage, checks
