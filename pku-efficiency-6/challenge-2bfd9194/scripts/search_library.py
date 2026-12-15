#!/usr/bin/env python3
"""Portable metadata and evidence lookup. Check the sealed bundle before use."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def terms(s):
    tokens = set(re.findall(r"[a-z0-9]+",s.casefold()))
    for part in re.findall("[一-鿿]+",s):
        tokens.update(part[i:i+2] for i in range(len(part)-1))
    return tokens - set("the and or a an for from is of current version in how where what find 当前 现行 查找 检索 版本 什么 多少".split())


def mentioned(value, query):
    """An exact identifier, not a prefix of a different sample code."""
    value = str(value).strip().casefold()
    return bool(value and len(value) > 1 and re.search(
        r"(?<![a-z0-9_-])" + re.escape(value) + r"(?![a-z0-9_-])", query.casefold()))


def scope_terms(paths, units, query):
    # Named locations distinguish otherwise identical filenames or measurements.
    parts = {part for p in paths for part in Path(p).parts[:-1]}
    for unit in units[:20]:
        label = re.fullmatch(r"(?i)\s*(?:站点|地点|组别|实验室|位置|site|station|location|group|lab)\s*[:：=]\s*(.{2,60})",unit["text"])
        if label:
            parts.add(label[1].strip())
    return sorted(p for p in parts if not p.isdigit() and mentioned(p, query))


def table_hit(headers, unit, query, words):
    cells = unit.get("cells")
    if not headers or not cells or len(headers["cells"]) != len(cells):
        return None
    keys = [str(value).strip() for value in cells if mentioned(value,query)]
    if not keys:
        return None
    pairs = []
    for col,val in zip(headers["cells"], cells):
        col = str(col).strip()
        val = str(val).strip()
        if not val or val in keys or not (words & terms(col)):
            continue
        # Keep spelling and case from the header. A column name alone is not evidence of a unit.
        m = re.search(r"(?:\(|（|\[)([^\])）]+)[\])）]$|[_ ]([A-Za-zµμ°/%]+)$",col)
        unit_label = (m[1] or m[2]).strip() if m else ""
        if unit_label and not re.fullmatch(r"(?i)(?:[fpnumkgtµμ]?s|sec|h|min|[numkµμ]?m|cm|mm|[kmµμ]?g|[mkµμ]?v|[mkµμ]?w|[mkµμ]?a|[kmgt]?hz|°c|K|%|ppm|dB|bar|kpa|m/s|mg/l)",unit_label):
            unit_label = ""
        pairs.append(dict(column=col, value=val, unit=unit_label))
    return dict(header_locator=headers["locator"], header=headers["text"], keys=keys, measurements=pairs)


def best_unit(units, query):
    cleaned = re.sub(r"[^\s]*[.]\w+", " ", query)
    words = terms(cleaned)
    best, selected, header = 0, {}, None
    sample_ids = re.findall(r"(?i)(?<![a-z0-9_-])[a-z]+[-_]\d+[a-z0-9-]*(?![a-z0-9_-])",query)
    for u in units:
        text = u["text"]
        score = len(words & terms(text)) + 3 * (query.casefold() in text.casefold())
        table = None
        if u.get("cells"):
            if header is None:
                header = u
                score = 0  # A header labels the data, not a sample result.
            else:
                if sample_ids and not any(mentioned(key,text) for key in sample_ids):
                    continue
                table = table_hit(header,u,query,words)
                if table:
                    score += 8 + len(table["measurements"])
        if score > best:
            best = score
            start = max(0,min((text.casefold().find(w) for w in words if w in text.casefold()), default=0)-80)
            selected = dict(text=text[start:start+400],locator=u["locator"])
            if table:
                selected["table"] = table
    return best, selected


def describe(hit):
    row = hit.get("table",{})
    lines = [f"{hit['src']}[{hit['locator']}] {hit['excerpt']}"]
    for col in row.get("measurements",[]):
        lines.append(f"{col['column']} = {col['value']} {col['unit']} ({row['header_locator']})".strip())
    return " · ".join(lines)


def lookup(index, query, root, k=8):
    cleaned = re.sub(r"[^\s]*[.]\w+", " ", query)
    hits = []
    history = bool(re.search(r"历史|旧版|撤回|\b(?:history|superseded|prior|historical)\b",cleaned,re.I))
    checked = {}
    for doc in index["documents"]:
        route = any(p.casefold() in query.casefold() or Path(p).name.casefold() in query.casefold()
                    for p in doc["paths"] + ([] if history else doc["resolved_from"]))
        scope = scope_terms(doc["paths"],doc["units"],query)
        found = {k:v for k,v in doc.get("fields",{}).items() if isinstance(v,str) and mentioned(v,query)}
        scope.extend(found.values())
        score, unit = best_unit(doc["units"],query)
        if found and not score:
            score,unit=1,dict(fields=found)
        if not route and not score:
            continue
        target = doc["dst"]
        if target not in checked:
            path = Path(root).resolve() / target
            if not path.resolve().is_relative_to(Path(root).resolve()) or path.is_symlink():
                raise ValueError("unsafe target")
            h = hashlib.sha256()
            with path.open("rb") as f:
                for b in iter(lambda:f.read(1048576), b""):
                    h.update(b)
            checked[target] = h.hexdigest()
        if checked[target] != doc["sha256"]:
            raise ValueError("Changed copy: " + target)
        rank = int(doc["role"] == ("superseded_or_retracted" if history else "canonical_current"))
        hits.append(((route, len(scope), bool(unit.get("table")), bool(score), rank, score),dict(scope=scope,src=doc["src"], dst=target, sha256=doc["sha256"],
                                                          role=doc["role"], matched_by_path=route,
                                                          matched_text=bool(score), evidence=unit)))
    return [r[1] for r in sorted(hits, key=lambda r:r[0], reverse=True)[:k]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", required=True)
    parser.add_argument("--index", type=Path, default=Path(__file__).resolve().with_name("library_index.json"))
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    if not args.query.strip() or args.limit <= 0:
        parser.error("Use a nonempty query and positive limit")
    print(json.dumps(lookup(json.loads(args.index.read_text(encoding="utf-8")),args.query,args.index.parent,args.limit),
                     ensure_ascii=False, indent=2))
