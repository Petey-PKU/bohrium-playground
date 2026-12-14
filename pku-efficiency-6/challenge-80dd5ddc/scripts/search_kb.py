#!/usr/bin/env python3
"""Coordinate search, citation assembly and non-destructive library repair."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys

from doc_extract import (append_operation_log, audit_input_library, compute_version_diff,
                         inspect_permissions_and_symlink, utc_now_iso)
from evidence import digest, parts, HIST
from integrity import check_roots, safe_output, strict_loads
from repairs import check_route, repair
from workorder import parse_case_workorder


def tokenize_bilingual(text):
    for token in re.findall(r"[a-z0-9α-ωμ°]+(?:[._\-/][a-z0-9α-ωμ°]+)*", text.casefold()):
        yield token
        bits = re.split(r"[._\-/]+", token)
        if len(bits) > 1:
            yield from bits
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        for i in range(max(1, len(run) - 1)):
            yield run[i:i+2]


def routes(kb):
    result = {d["rel_path"]: d["rel_path"] for d in kb["documents"]}
    for e in kb.get("repairs", []):
        result[e["dst"]] = e["indexed_source"]
    return result


class Retrieval:
    """Compute document frequency and term counts once for each query batch."""

    def __init__(self, kb, ext=None, path=None, exclude=(), version="all", collapse=True):
        self.aliases = {g["sha256"]:g["files"] for g in kb["exact_duplicates"]}
        self.options = dict(ext=ext, path=path, exclude=sorted(exclude), version=version, collapse=collapse)
        self.rows, self.df = [], Counter()
        target = routes(kb).get(path)
        excluded = set(exclude)
        seen = set()
        self.roles = kb.get("version_authority", {})
        def rank_source(c):
            mirror = self.roles.get(c["rel_path"], {}).get("source") == "exact_duplicate"
            return (c["version_role"] != "canonical_current", mirror, c["rel_path"])
        for ch in sorted(kb["chunks"], key=rank_source):
            role, rel = ch["version_role"], ch["rel_path"]
            if version == "canonical" and role != "canonical_current":
                continue
            if version == "historical" and role != "superseded_or_retracted":
                continue
            if ext and ch["ext"].lower() != ext.lower() or rel in excluded:
                continue
            if path and not (rel == target if target else path.casefold() in rel.casefold()):
                continue
            key = (ch["sha256"], ch["locator"])
            if collapse and key in seen:
                continue
            seen.add(key)
            terms = Counter(tokenize_bilingual(ch["text"] + " " + (ch.get("table_header") or "")))
            self.rows.append((ch, terms, sum(terms.values())))
            self.df.update(terms.keys())
        self.avg = max(1, sum(n for _,_,n in self.rows) / max(1, len(self.rows)))

    def search(self, query, top_k=8):
        if top_k < 1 or not isinstance(query, str) or not query.strip():
            raise ValueError("Expected meaningful query and positive top-k")
        tokens = set(tokenize_bilingual(query))
        n = len(self.rows)
        scored = []
        for ch, tf, length in self.rows:
            matches = sorted(tokens.intersection(tf))
            score = sum(math.log1p((n-self.df[t]+0.5)/(self.df[t]+0.5)) *
                        (2.5 * tf[t] / (tf[t] + 1.5 * (0.25 + 0.75 * length / self.avg))) for t in matches)
            txt = ch["text"]
            literal = txt.casefold().find(query.strip().casefold())
            score += 3 if literal >= 0 else 0
            if not score:
                continue
            role = ch["version_role"]
            score *= {"canonical_current":1.35, "superseded_or_retracted":0.45}.get(role, 1)
            hit = {key: ch.get(key) for key in ("chunk_id","rel_path","version_role","locator","page",
                   "paragraph_index","line_start","line_end","sheet","row","table_index","slide","sha256",
                   "header_locator","source_method")}
            start = min(max(0, literal-250), max(0, len(txt)-800))
            hit.update(authority=self.roles.get(ch["rel_path"]), score=round(score, 5), matched_terms=[t[:80] for t in matches[:30]],
                       duplicate_aliases=[p for p in self.aliases.get(ch["sha256"], []) if p != ch["rel_path"]],
                       text=txt[start:start+800], text_start=start, text_length=len(txt),
                       table_header=(ch.get("table_header") or "")[:300] or None)
            scored.append(hit)
        scored.sort(key=lambda h:(h["version_role"] == "superseded_or_retracted", -h["score"],
                                  h["rel_path"], h["locator"]))
        return scored[:top_k]

    def run(self, query, top_k, qid=None):
        hits = self.search(query, top_k)
        out = dict(id=qid, hit_count=len(hits), hits=hits)
        log = dict(op="kb_search", status="ok", question_id=qid, query_sha256=digest(query),
                   filters={**self.options, "top_k":top_k}, indexed_units=len(self.rows), hit_count=len(hits),
                   hit_ids=[h["chunk_id"] for h in hits], timestamp=utc_now_iso())
        return out, log


def bm25_search(kb_index, query, top_k=8, ext_filter=None, path_filter=None, exclude_paths=None,
                version_mode="all", collapse_duplicates=True, work_dir=None):
    return Retrieval(kb_index, ext_filter, path_filter, exclude_paths or (), version_mode,
                     collapse_duplicates).search(query, top_k)


def auto_search(kb, workorder):
    items = workorder["explicit_questions"] + workorder["searches"]
    if not items:
        return [], []
    engine = Retrieval(kb)
    results, log = [], []
    for q in items:
        row, event = engine.run(q["question"], 6, q["id"])
        event.update(source=q["source"])
        results.append(row)
        log.append(event)
    return results, log


def _citation(kb, args):
    matches = [c for c in kb["chunks"] if c["chunk_id"] == args.chunk]
    if len(matches) != 1:
        raise ValueError("Unknown or ambiguous chunk")
    ch = matches[0]
    options = list(parts(ch))
    if args.cell:
        options = [v for v in options if v[0] == args.cell]
    if len(options) != 1:
        raise ValueError("Choose --cell from " + str([name for name,_ in parts(ch)][:40]))
    name, text = options[0]
    if args.start < 0 or args.end is not None and (args.end <= args.start or args.end > len(text)):
        raise ValueError("Invalid character span")
    quote = text[args.start:args.end]
    if not quote.strip():
        raise ValueError("Empty quote")
    role = args.role or {"superseded_or_retracted":"historical_comparison", "conflict":"conflict_evidence"}.get(
        ch["version_role"], "primary_evidence")
    if (not isinstance(role, str) or not role.strip() or
        (ch["version_role"] == "superseded_or_retracted" and role not in HIST) or
        (ch["version_role"] == "conflict" and role not in {"conflict_evidence", "comparison", "conflict"})):
        raise ValueError("Citation role contradicts source status")
    result = dict(file_path=ch["rel_path"], locator=ch["locator"], source_sha256=ch["sha256"],
                  version_role=ch["version_role"], verbatim_quote=quote, citation_role=role)
    if name:
        result["cell"] = name
    return result


def _assemble(kb, value):
    """Expand grouped selections in a single index read. Preserve the author's keys."""
    groups = strict_loads(sys.stdin.read() if value == "-" else value)
    if not isinstance(groups, dict) or not groups:
        raise ValueError("Expected nonempty object of question keys and selections")
    result = {}
    for key, rows in groups.items():
        if not isinstance(rows, list) or not rows:
            raise ValueError("Expected a nonempty list of chunk IDs or selections for " + key)
        result[key] = []
        for item in rows:
            spec = {"chunk": item} if isinstance(item, str) else item
            if not isinstance(spec, dict) or "chunk" not in spec or set(spec) - {"chunk", "start", "end", "role", "cell"}:
                raise ValueError("Unsupported citation selection")
            if any(type(spec[k]) is not int for k in ("start", "end") if k in spec):
                raise ValueError("Use integer offsets")
            args = argparse.Namespace(**{"start":0, "end":None, "role":None, "cell":None, **spec})
            result[key].append(_citation(kb, args))
    return result


def _batch(path):
    perm = inspect_permissions_and_symlink(path, path.parent)
    if not perm["effective_readable"] or not perm["is_regular_file"] or perm["is_symlink"]:
        raise ValueError("Expected readable, regular query file")
    if path.name == "case.json":
        wo = parse_case_workorder(path.parent)
        return wo["explicit_questions"] + wo["searches"]
    raw = strict_loads(path.read_bytes())
    if isinstance(raw, dict):
        raw = [q for k in ("questions","queries","searches") for q in raw.get(k, [])]
    return [dict(id=q.get("id", f"Q{i}") if isinstance(q,dict) else f"Q{i}",
                 question=(q.get("question") or q.get("query")) if isinstance(q,dict) else q)
            for i,q in enumerate(raw,1)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("search","batch-search","read","cite","cite-batch","diff","op-copy","op-alias","render-preview"):
        help_text = {
            "cite-batch":"Expand --selections JSON mapping question keys to lists of chunk IDs or objects (chunk, cell, start, end, role). Use - for stdin.",
            "cite":"Print citation JSON. Copy chunk_id from search/read. --cell C17 for XLSX or --cell 'cell 2 paragraph 1' for DOCX. Optional zero-based --start and exclusive --end.",
            "read":"Read indexed units by exact source or repaired path. Use --locator or one-based unit numbers --start/--end. --offset is zero-based.",
            "batch-search":"Search each question and search in case.json, or use a JSON array.",
            "search":"Search content and table context, optionally filtered by version.",
            "op-copy":"Install an authorized original at an exact output-relative path. Collisions are refused.",
            "op-alias":"Install a verified pointer. Default canonical is an input path. Use --namespace output for a logged copy.",
            "diff":"Compare readable, exportable files by exact input-relative paths.",
            "render-preview":"Render an editable output artifact and record provenance."
        }[cmd]
        p = sub.add_parser(cmd, help=help_text, description=help_text)
        if cmd in ("search","batch-search","read","cite","cite-batch"):
            p.add_argument("--index", type=Path, required=True)
        if cmd != "render-preview":
            p.add_argument("--work", type=Path, help="Use matching work directory for source operations")
        if cmd in ("search","batch-search","read","diff","cite","cite-batch"):
            p.add_argument("--log-dir", type=Path)
        if cmd in ("search","batch-search"):
            p.add_argument("--top-k", type=int, default=8)
            p.add_argument("--version", choices=["all","canonical","historical"], default="all")
            p.add_argument("--ext")
            p.add_argument("--path")
            p.add_argument("--exclude", action="append", default=[])
            p.add_argument("--no-collapse-dups", action="store_true")
            if cmd == "search":
                p.add_argument("--query", required=True)
            else:
                p.add_argument("--queries-json", type=Path, required=True)
        if cmd in ("read","cite"):
            p.add_argument("--start", type=int, default=None if cmd == "read" else 0)
            p.add_argument("--end", type=int, default=None)
        if cmd == "read":
            p.add_argument("--doc", required=True, help="Exact source path or installed repair path")
            p.add_argument("--locator", help="Exact source coordinate, e.g. L9 or P2:Para1")
            p.add_argument("--offset", type=int, default=0)
            p.add_argument("--chars", type=int, default=2000)
        if cmd == "cite-batch":
            p.add_argument("--selections", required=True)
        if cmd == "cite":
            p.add_argument("--chunk", required=True)
            p.add_argument("--cell")
            p.add_argument("--role")
        if cmd in ("diff","op-copy","op-alias"):
            p.add_argument("--input", type=Path, required=True)
        if cmd == "diff":
            p.add_argument("--a", required=True)
            p.add_argument("--b", required=True)
        if cmd in ("op-copy","op-alias","render-preview"):
            p.add_argument("--output", type=Path, required=True)
        if cmd in ("op-copy","op-alias"):
            p.add_argument("--src", required=True)
            p.add_argument("--dst", required=True)
        if cmd == "op-alias":
            p.add_argument("--canonical", required=True)
            p.add_argument("--namespace", choices=("input","output"), default="input")
        if cmd == "render-preview":
            p.add_argument("--file", required=True)
            p.add_argument("--out-dir", default="previews")
    a = parser.parse_args()
    cmd = a.cmd
    logs = []
    status = 0
    if cmd in ("op-copy","op-alias"):
        check_roots(a.input, a.output, a.work)
        result = repair(a)
    elif cmd == "render-preview":
        from preview import render
        check_roots(None, a.output)
        def relative(value):
            p = Path(value)
            return p.relative_to(a.output).as_posix() if p.is_absolute() else value
        result = render(a.output, relative(a.file), relative(a.out_dir))
        append_operation_log(a.output / "operations_log.json", result)
        status = 0 if result["status"] == "ok" else 1
    elif cmd == "diff":
        check_roots(a.input, a.log_dir, a.work)
        docs = {d["rel_path"]:d for d in audit_input_library(a.input.resolve(), work_dir=a.work)["documents"]
                if not d["signals"]["disclosure_prohibited"] and d["extract_ok"] and d["units"]}
        result = compute_version_diff(docs[a.a], docs[a.b])
        logs.append(dict(op="kb_diff", a=a.a, b=a.b, status="ok"))
    else:
        kb = strict_loads(safe_output(a.index.parent, a.index.name).read_bytes())
        if a.log_dir and a.log_dir.resolve() != a.index.parent.resolve():
            raise ValueError("Log into the index directory")
        if cmd == "read":
            check_route(a.index.parent, kb, a.doc)
            target = routes(kb).get(a.doc)
            units = [c for c in kb["chunks"] if c["rel_path"] == target]
            if a.locator is not None:
                if a.start is not None or a.end is not None:
                    raise ValueError("Choose a locator or unit indices")
                at = [i for i,c in enumerate(units, 1) if c["locator"] == a.locator]
                if len(at) != 1:
                    raise ValueError("Unknown or ambiguous source coordinate")
                a.start = a.end = at[0]
            else:
                a.start = 1 if a.start is None else a.start
                a.end = a.start + 199 if a.end is None else a.end
                if a.end < a.start:
                    raise ValueError("Invalid unit range")
            selected = units[a.start-1:a.end]
            if a.start < 1 or not selected or a.chars < 1 or a.offset < 0:
                raise ValueError("No indexed units in range; check exact path and permissions")
            lines = []
            for i,c in enumerate(selected, a.start):
                t = c["text"]
                fragment = t[a.offset:a.offset+a.chars]
                if not fragment:
                    continue
                lines.append(f"[{i}/{len(units)} {c['chunk_id']} | {target} | {c['locator']} chars {a.offset}:{a.offset+len(fragment)}/{len(t)}] {fragment}")
                if c.get("cells_ref"):
                    lines.append("  " + str(c["cells_ref"])[:500])
            if not lines:
                raise ValueError("Offset outside all selected units")
            result = "\n".join(lines)
            logs.append(dict(op="kb_read", doc=target, start=a.start, end=a.end, offset=a.offset, chars=a.chars, status="ok"))
        elif cmd == "cite-batch":
            result = _assemble(kb, a.selections)
            logs.append(dict(op="kb_cite_batch", status="ok", quote_hashes=[
                digest(c["verbatim_quote"]) for items in result.values() for c in items]))
        elif cmd == "cite":
            result = _citation(kb, a)
            logs.append(dict(op="kb_cite", chunk_id=a.chunk, quote_sha256=digest(result["verbatim_quote"]), status="ok"))
        else:
            check_route(a.index.parent, kb, a.path)
            engine = Retrieval(kb, a.ext, a.path, a.exclude, a.version, not a.no_collapse_dups)
            items = [dict(id=None, question=a.query)] if cmd == "search" else _batch(a.queries_json.resolve() if not a.queries_json.is_symlink() else a.queries_json)
            if not items:
                raise ValueError("Empty or unrecognized query set")
            rows = []
            for q in items:
                row, event = engine.run(q["question"], a.top_k, q["id"])
                rows.append(row)
                logs.append(event)
            result = rows[0] if cmd == "search" else dict(batch_count=len(rows), results=rows)
    for event in logs:
        if a.log_dir:
            append_operation_log(safe_output(a.log_dir, "operations_log.json"), event)
    print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2))
    return status


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        print("Search/repair failed:", str(exc) if isinstance(exc, ValueError) else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
