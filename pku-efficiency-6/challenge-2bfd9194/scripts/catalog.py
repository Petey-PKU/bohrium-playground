"""Provenance, searchable handover and reproducible projections for the library."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

import authority as rules
from search_library import best_unit, scope_terms, describe
from doc_extract import compute_version_diff, safe_output, sha256_file, strict_loads

RESERVED = {
    "result.json", "library_manifest.json", "operations_log.json", "search_results.json",
    "INPUT_SHA256SUMS.txt", "SHA256SUMS.txt", "audit_report.json", "replay_verify.py",
    "directory_tree.txt", "metadata_catalog.csv", "operations-log.json", "handover_report.md",
    "library_index.json", "search_library.py", "version_lineage.json", "exceptions_and_recovery.json",
}
COPY = {"copy", "ingest", "restore", "quarantine"}
LINK = {"alias", "redirect"}


def file_path(root, rel):
    path = safe_output(root, rel)
    if path.is_dir() or Path(rel).parts[0].casefold() in {s.casefold() for s in RESERVED}:
        raise ValueError(f"Reserved destination or existing directory: {rel!r}")
    return path


def save(path, data, *, generated=False):
    """Atomically publish a generated projection or create a non-overwriting artifact."""
    if not isinstance(data, str):
        data = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    raw = data.encode("utf-8")
    if not generated and path.exists():
        if sha256_file(path) == hashlib.sha256(raw).hexdigest():
            return
        raise ValueError(f"Destination occupied: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(raw)
            f.close()
            if generated:
                os.replace(tmp, path)
            else:
                os.link(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def load(path):
    return strict_loads(path.read_text(encoding="utf-8"))


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def source(docs, src, *, archive=False):
    doc = docs.get(src)
    require(doc and doc["sha256"] and doc["permissions"]["effective_readable"],
            f"Unavailable or unknown source: {src}")
    sig = doc["signals"]
    require(not sig["disclosure_prohibited"] or (archive and sig.get("owner_archive_only")),
            f"Policy prohibits this operation on {src}. Record skip with recovery.")
    return doc


def evidence(docs, ref):
    hit = re.fullmatch(r"(.+?)\s*\[([^\]]+)\]", str(ref))
    require(hit, "Evidence must be a file[locator] reference")
    path, loc = hit.groups()
    matches = [u["text"] for u in source(docs, path)["units"] if u["locator"] == loc]
    require(len(matches) == 1, f"Missing or ambiguous evidence: {ref}")
    return path, matches[0]


def spellings(docs, path):
    name = Path(path).name
    return {path, name} if sum(Path(p).name == name for p in docs) == 1 else {path}


def mentions(docs, path, text):
    return bool(rules.mentions(text, spellings(docs, path)))


def direction(docs, authority, ref, old, new, *, redirect=False):
    """Accept a directional source statement or a matched pair of internal status markers."""
    origin, text = evidence(docs, ref)
    before, after = authority.get(old, {}), authority.get(new, {})
    if (before.get("role") in {"canonical_current", "conflict"}
            or after.get("role") in {"superseded_or_retracted", "conflict"}
            or before.get("superseded_by") not in (None, new)):
        return False
    if origin == new and not redirect:
        title = docs[new]["metadata_provenance"].get("title", {}).get("value")
        return (bool(title) and title == docs[old]["metadata_provenance"].get("title", {}).get("value")
                and after.get("role") == "canonical_current" and before.get("role") == "superseded_or_retracted"
                and after.get("evidence") == ref)
    if origin in {old, new} or not docs[origin]["signals"]["is_admin_or_note_file"]:
        return False
    if (before.get("superseded_by") == new and ref in before.get("evidence", "").split("; ")
            and ref in after.get("evidence", "").split("; ") and mentions(docs, old, text)
            and mentions(docs, new, text)):
        return True
    if not redirect:
        return False
    for clause in re.split(r"[;\n；。]", text):
        if rules.NEGATIVE.search(clause):
            continue
        a = rules.mentions(clause, spellings(docs, old))
        b = rules.mentions(clause, spellings(docs, new))
        if len(a) == len(b) == 1 and a[0][2] < b[0][0]:
            separator = clause[a[0][2]:b[0][0]].strip(" \t`'\"")
            if re.fullmatch(r"(?i)(?:->|→|redirects? to|is an alias of|重定向到|指向)", separator):
                return True
    return False


def curate(docs, mapping):
    require(isinstance(mapping, dict), "metadata_overrides must be keyed by input path")
    curated = {}
    for path, fields in mapping.items():
        source(docs, path)
        require(isinstance(fields, dict), f"Expected field mapping for {path}")
        curated[path] = {}
        for k, v in fields.items():
            if v is None:
                curated[path][k] = None
                continue
            obj = v if isinstance(v, dict) else {"value": v}
            val = obj["value"]
            values = val if isinstance(val, list) else [val]
            require(values and all(isinstance(x, (str, int, float)) and str(x).strip() for x in values),
                    f"Missing value for {path}/{k}")
            origin = obj.get("source_file", path)
            loc = obj.get("source_locator")
            matches = [u for u in source(docs, origin)["units"]
                       if (not loc or loc == u["locator"]) and all(str(x) in u["text"] for x in values)
                       and (origin == path or mentions(docs, path, u["text"]))]
            require(matches, f"Unsubstantiated {path}/{k} in {origin} at {loc}")
            text = matches[0]["text"]
            if k in {"author", "authors"}:
                for line in text.splitlines():
                    if any(str(x) in line for x in values):
                        require(not re.match(r"(?i)^\s*(operator|maintainer|操作员|维护者)\s*[:：]", line),
                                f"Role mismatch: {path}/{k}")
            curated[path][k] = dict(value=val, source_file=origin, source_locator=matches[0]["locator"],
                                     method="unit_match", review_status="curated")
    return curated


def lineage(docs, authority, items):
    require(isinstance(items, list), "version_decisions must be a list")
    newer, current, clean = {}, set(), []
    for item in items:
        c = item["canonical"]
        predecessors = item.get("supersedes", [])
        if isinstance(predecessors, str):
            predecessors = [predecessors]
        require(isinstance(predecessors, list), "Expected supersedes list")
        ref = item["evidence"]
        origin, text = evidence(docs, ref)
        current.add(c)
        canon = source(docs, c)
        require(authority.get(c, {}).get("role") not in {"superseded_or_retracted", "conflict"},
                f"Canonical contradicts authority: {c}")
        require(authority.get(c, {}).get("role") == "canonical_current"
                and ref in authority[c].get("evidence", "").split("; "),
                f"Evidence must designate {c} as current at the supplied locator")
        changes = []
        for p in predecessors:
            old = source(docs, p)
            auth = authority.get(p, {})
            require(auth.get("role") not in {"canonical_current", "conflict"}
                    and auth.get("superseded_by") in (None, c)
                    and old["sha256"] != canon["sha256"] and newer.setdefault(p, c) == c,
                    f"Conflicting or duplicate predecessor: {p}")
            require(direction(docs, authority, ref, p, c),
                    f"Evidence does not identify predecessor: {p}")
            if old["units"] and canon["units"]:
                changes.append(compute_version_diff(old, canon))
        clean.append(dict(canonical=c, supersedes=predecessors, evidence=ref,
                          authority_sha256=docs[origin]["sha256"], comparisons=changes))
    require(not current.intersection(newer), "Canonical also listed as superseded")
    return clean


def search(audit, query, operations=(), limit=8, identifier=None, decisions=()):
    """Route identifiers first, score one real coordinate per document, collapse duplicates."""
    require(isinstance(query, str) and query.strip() and limit > 0, "Nonempty query and positive limit required")
    q = query.casefold()
    # old.md and current.md are identifiers, not intent clues.
    cleaned = re.sub(r"[^\s]*[.]\w+", " ", q)
    history = bool(re.search(r"\b(old|history|historical|prior|retracted)\b|旧版|历史|初稿", cleaned))
    dest, links, roles = defaultdict(list), defaultdict(list), deepcopy(audit["version_authority"])
    aliases = set()
    for d in decisions:
        roles[d["canonical"]] = dict(role="canonical_current", evidence=d["evidence"])
        for p in d["supersedes"]:
            roles[p] = dict(role="superseded_or_retracted", superseded_by=d["canonical"], evidence=d["evidence"])
    for r in operations:
        if r.get("status") != "ok":
            continue
        if r["op"] in COPY - {"quarantine"}:
            dest[r["src"]].append(r["dst"])
        if r["op"] in LINK:
            if r["op"] == "alias":
                aliases.add(r["src"])
            if r["op"] == "alias" or not history:
                links[r["canonical_src"]].extend([r["src"], r["dst"]])
    for p, auth in audit["version_authority"].items():
        if auth.get("canonical_path"):
            links[auth["canonical_path"]].append(p)
    if not history:
        for p, auth in roles.items():
            if auth.get("superseded_by"):
                successor = auth["superseded_by"]
                seen = {p}
                while successor not in seen:
                    links[successor].append(p)
                    seen.add(successor)
                    successor = roles.get(successor, {}).get("superseded_by")
                    if not successor:
                        break
    hits, excluded = [], []
    for doc in audit["documents"]:
        src = doc["rel_path"]
        if (doc["signals"]["disclosure_prohibited"] or not doc["units"]
                or any(r.get("src") == src and r.get("op") in ("skip", "quarantine") for r in operations)
                and not dest[src]):
            excluded.append(src)
            continue
        role = roles.get(src, {}).get("role", "unknown")
        routes = [p for p in dict.fromkeys([src] + dest[src] + links[src])
                  if rules.mentions(q, {p.casefold(), Path(p).name.casefold()})]
        best, picked = best_unit(doc["units"], query)
        loc, sample = picked.get("locator"), picked.get("text")
        scope = scope_terms([src] + dest[src],doc["units"],query)
        if routes and not best and role and doc["units"]:
            unit = next((u for u in doc["units"] if u["text"].strip()), None)
            if unit:
                loc, sample = unit["locator"], unit["text"][:240]
        if not best and not routes:
            continue
        rank = (2 if role == ("superseded_or_retracted" if history else "canonical_current")
                else 0 if role in {"conflict", "superseded_or_retracted"} else 1)
        primary = roles.get(src, {}).get("source") != "exact_duplicate" and src not in aliases
        hits.append(((bool(routes), len(scope), bool(picked.get("table")), rank, best, primary), dict(
            scope=scope, table=picked.get("table",{}),
            src=src, sha256=doc["sha256"], role=role, authority=roles.get(src),
            locator=loc, excerpt=sample, routed_by=routes, text_match=bool(best), destinations=list(dict.fromkeys(dest[src])),
            extraction_status=doc["extraction_status"])))
    unique = {}
    for _, item in sorted(hits, key=lambda v: v[0], reverse=True):
        if item["sha256"] in unique:
            unique[item["sha256"]].setdefault("duplicates", []).append(item["src"])
        else:
            unique[item["sha256"]] = item
    chosen = list(unique.values())[:limit]
    if chosen and chosen[0]["scope"]:
        chosen = [h for h in chosen if h["scope"] or h["routed_by"]]
    if chosen and chosen[0]["table"]:
        chosen = [h for h in chosen if h["table"] or h["routed_by"]]
    answer = describe(chosen[0]) if chosen and chosen[0]["text_match"] else None
    return dict(id=identifier, answer=answer, query_sha256=hashlib.sha256(query.encode()).hexdigest(),
                total=len(audit["documents"]), excluded=excluded, matched=len(chosen), hits=chosen)


def projections(audit, ops, overrides, decisions):
    docs = {d["rel_path"]: d for d in audit["documents"]}
    manifest = deepcopy(audit["manifest_6dim"])
    dims = manifest["dimensions"]
    curated = curate(docs, overrides)
    versions = lineage(docs, audit["version_authority"], decisions)
    dims["2_metadata_fields"]["curated_metadata"] = curated
    dims["5_version_diffs"]["adjudicated_version_lineage"] = versions
    actions = defaultdict(list)
    paths = set()
    for op in ops:
        if op.get("status") in {"ok", "skipped_with_reason"}:
            if op.get("src") in docs:
                actions[op["src"]].append(op)
            if op.get("dst"):
                paths.add(op["dst"])
            paths.update(x["dst"] for x in op.get("extracted_files", []))
    dims["3_directory_hierarchy"]["operation_targets"] = sorted(paths)
    manifest["applied_operations_summary"] = dict(Counter(op["op"] for op in ops if op.get("status") == "ok"))
    work = audit["workorder"]
    searches = [search(audit, req["question"], ops, identifier=req["id"], decisions=versions)
                for req in work.get("searches", []) + work.get("explicit_questions", [])]
    placements={r["src"]:r for r in ops if r.get("op") in COPY-{"quarantine"} and r.get("status")=="ok"}
    for i,sr in enumerate(searches):
        picked=next((r for r in reversed(ops) if r["op"]=="search" and r.get("id")==sr["id"]
                    and r.get("query_sha256")==sr["query_sha256"] and "sources" in r),None)
        if picked is None:
            continue
        refs=picked["sources"]
        require(all(p in placements and not docs[p]["signals"]["disclosure_prohibited"] for p in refs),
                "Selection needs a verified public placement")
        hits=[dict(src=p,sha256=docs[p]["sha256"],dst=placements[p]["dst"]) for p in refs]
        searches[i]=dict(id=sr["id"],query_sha256=sr["query_sha256"],matched=len(hits),
                         sources=refs,hits=hits)
        if picked.get("response") is not None:
            row=picked["response"]
            require(row.get("id")==sr["id"] and refs==[row.get("src")],"Answer lacks its selected source")
            searches[i]["response"]=row
    catalog = io.StringIO(newline="")
    fields = ["title", "authors", "operator", "maintainer", "date", "version_marker",
              "doc_id", "project_id", "doi", "instrument", "status_marker"]
    keys = sorted({k for doc in docs.values() for k in doc["metadata_provenance"]} |
                  {k for row in curated.values() for k in row})
    fields.extend(k for k in keys if k not in fields)
    def row(items):
        cells = []
        for val in items:
            s = "" if val is None else str(val)
            cells.append("'" + s if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")) else s)
        csv.writer(catalog).writerow(cells)
    row(["doc_id", "input_path", "output_actions", "output_paths", "sha256", "size_bytes", "mode_octal",
         "version_role", "alias_targets", "extraction_status", *("doc_id_extracted" if k == "doc_id" else k for k in fields), "provenance_sources", "status_note"])
    for src, doc in docs.items():
        records = actions[src]
        meta = dict(doc["metadata_provenance"], **curated.get(src, {}))
        prov = [f"{k}@{v['source_file']}[{v['source_locator']}]({v['method']})" for k, v in meta.items() if v]
        row([doc["doc_id"], src, "; ".join(r["op"] for r in records), "; ".join(r["dst"] for r in records if r.get("dst")),
             doc["sha256"], doc["permissions"]["size_bytes"], doc["permissions"]["mode_octal"],
             audit["version_authority"].get(src, {}).get("role"),
             "; ".join(r["canonical_namespace"] + ":" + r["canonical_target"] for r in records if r["op"] in LINK),
             doc["extraction_status"],
             *((meta.get(k) or {}).get("value") for k in fields), "; ".join(prov),
             "POLICY_DISCLOSURE_PROHIBITED" if doc["signals"]["disclosure_prohibited"] else
             "; ".join(r.get("reason") or r["status"] for r in records)])
    return manifest, catalog.getvalue(), searches
