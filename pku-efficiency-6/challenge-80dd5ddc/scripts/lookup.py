#!/usr/bin/env python3
"""Read-only search over an exported, access-filtered index. Python 3.9+, offline."""
import argparse
from collections import Counter, defaultdict
import datetime
import hashlib
import json
import math
from pathlib import Path
import re


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


STOP = set("""the a an what which how who when where why is was are were in and or its to it for
of as at on by do does has have had that this per with if from about between their both then vs
provide please compare list give find report show tell any information evidence note following all
file files folder paper document source sources inside across difference differ current canonical
version versions page row line authoritatively according pdf txt docx pptx csv md xlsx json
什么 多少 是否 说明 哪些 请问 有没有 请列 列出 给出 分别 以及 及其 如何 哪个 提供 文档 文件 其中 当前
中的 引用 指出 进行 如果 还是 之间""".split())


BRIDGE = (
    ("阈值", "threshold"),("限值","limit"),("浓度","concentration"),("增益","gain"),
    ("波长","wavelength"),("压力","pressure"),("温度","temperature"),("时间","time"),
    ("时长","duration"),("流量","flow"),("湿度","humidity"),("漂移","drift"),("功率","power"),
    ("曝光","exposure"),("样本","sample"),("样品","sample"),("质量","mass"),("日期","date"),
    ("速率","rate"),("电流","current"),("电压","voltage"),("频率","frequency"),("作者","author"),
    ("撤回","retracted"),("操作员","operator"),("转速","rpm"),("许可","permission"))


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


def named(query, paths):
    """An explicit file or unique basename is routing information, never factual support."""
    counts = Counter(Path(p).name.casefold() for p in paths)
    for p in paths:
        choices = [p]
        if counts[Path(p).name.casefold()] == 1:
            choices.append(Path(p).name)
        if any(re.search(r"(?<![a-z0-9_.-])" + re.escape(n) + r"(?![a-z0-9_-])", query, re.I)
               for n in choices):
            yield p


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
        self.docs = {d["rel_path"]: d for d in kb["documents"]}
        self.paths = routes(kb)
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
        routed = {self.paths[p] for p in named(query, self.paths)}
        target_hashes = {self.docs[p]["sha256"] for p in routed if p in self.docs}
        # Prevent paths and generic question words from becoming content evidence.
        topic = re.sub(r"(?i)[a-z0-9_./-]+\.(?:txt|md|pdf|docx|xlsx|pptx|csv|json|tsv)(?![a-z0-9_])", " ", query)
        tokens = set(tokenize_bilingual(topic)) - STOP
        for zh,en in BRIDGE:
            if zh in topic or en in tokens:
                tokens.update((en,zh))
        signals = set(re.findall(r"(?i)[a-z0-9]+(?:[_-][a-z0-9]+)+",topic.casefold()))
        historical = bool(re.search(r"(?i)old|prior|histor|earlier|supersed|retract|previous|draft|旧|原版|之前|撤回|历史|作废", query))
        n = len(self.rows)
        scored = []
        for ch, tf, length in self.rows:
            matches = sorted(tokens.intersection(tf))
            score = sum(math.log1p((n-self.df[t]+0.5)/(self.df[t]+0.5)) *
                        (2.5 * tf[t] / (tf[t] + 1.5 * (0.25 + 0.75 * length / self.avg))) for t in matches)
            txt = ch["text"]
            literal = txt.casefold().find(query.strip().casefold())
            score += 3 if literal >= 0 and tokens else 0
            role = ch["version_role"]
            target = ch["sha256"] in target_hashes
            if not score:
                continue
            if target:
                score *= 1.8
            score += 2 * len(signals.intersection(matches))
            if role == "canonical_current":
                score *= 1.15
            if role == "superseded_or_retracted":
                score *= 1.1 if target or historical else 0.75
            for key, pattern in (("row",r"(?i)(?:row\s*|第\s*)(\d+)(?:\s*行)?"),
                                 ("page",r"(?i)(?:page\s*|第\s*)(\d+)(?:\s*页)?"),
                                 ("slide",r"(?i)(?:slide\s*|幻灯片\s*)(\d+)")):
                if ch.get(key) and str(ch[key]) in re.findall(pattern, query):
                    score += 4
            hit = {key: ch.get(key) for key in ("chunk_id","rel_path","version_role","locator","page",
                   "paragraph_index","line_start","line_end","sheet","row","table_index","slide","sha256",
                   "header_locator","source_method")}
            if literal < 0:
                literal = next((txt.casefold().find(t) for t in sorted(matches,key=lambda t:(-len(t),t))
                                if t in txt.casefold()), 0)
            start = min(max(0, literal-160), max(0, len(txt)-800))
            hit.update(authority=self.roles.get(ch["rel_path"]), score=round(score, 5), matched_terms=[t[:80] for t in matches[:30]],
                       duplicate_aliases=[p for p in self.aliases.get(ch["sha256"], []) if p != ch["rel_path"]],
                       text=txt[start:start+800], text_start=start, text_length=len(txt),
                       table_header=(ch.get("table_header") or "")[:300] or None)
            hit["routed"] = target
            hit["pool"] = "administrative" if self.docs[ch["rel_path"]]["is_admin_or_note_file"] else role
            scored.append(hit)
        # Give each named or high-ranking source room for one result before its
        # lower-ranking neighbours. Preserve score order within each round.
        scored.sort(key=lambda h:(-h["score"], h["rel_path"], h["locator"]))
        counts, groups = Counter(), defaultdict(list)
        for h in scored:
            path = h["rel_path"]
            groups[counts[path]].append(h)
            counts[path] += 1
        return [h for group in groups.values() for h in group][:top_k]

    def run(self, query, top_k, qid=None):
        hits = self.search(query, top_k)
        targeted = sorted({self.paths[p] for p in named(query, self.paths)})
        blocked = [p for p in targeted if p in self.docs and
                   (not self.docs[p]["extract_ok"] or self.docs[p]["disclosure_prohibited"])]
        out = dict(id=qid, hit_count=len(hits), hits=hits, named_files=targeted, blocked_files=blocked)
        log = dict(op="kb_search", status="ok", question_id=qid, query_sha256=digest(query),
                   filters={**self.options, "top_k":top_k}, indexed_units=len(self.rows), hit_count=len(hits),
                   hit_ids=[h["chunk_id"] for h in hits], blocked_files=blocked, timestamp=utc_now_iso())
        return out, log


def parts(u, cell=""):
    """Yield citable text fragments, excluding generated labels and table delimiters."""
    if u.get("col_map"):
        for col, value in u["col_map"].items():
            ref = col + str(u["row"])
            if not cell or cell == ref:
                yield ref, value
    elif u.get("table_index"):
        for i, paras in enumerate(u["cell_paragraphs"], 1):
            for j, text in enumerate(paras, 1):
                ref = f"cell {i} paragraph {j}"
                if not cell or cell == ref:
                    yield ref, text
    else:
        yield "", u["text"]


def search_lines(records,query,top_k):
    tokens=set(tokenize_bilingual(query))-STOP
    ranked=[]
    for record in records:
        terms=set(tokenize_bilingual(record["text"]))
        score=len(tokens&terms)+3*int(query.casefold() in record["text"].casefold())
        if score:
            ranked.append((score,record))
    ranked.sort(key=lambda pair:-pair[0])
    return [row for _,row in ranked[:top_k]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["search", "read", "cite"], nargs="?", default="search")
    parser.add_argument("--index", type=Path, default=Path(__file__).with_name("kb_index.json"))
    parser.add_argument("--query", "-q")
    parser.add_argument("--top-k", type=int, default=12)
    parser.add_argument("--version", choices=["all","canonical","historical"], default="all")
    parser.add_argument("--path", "--doc", dest="path")
    parser.add_argument("--ext")
    parser.add_argument("--locator")
    parser.add_argument("--chunk")
    parser.add_argument("--cell")
    args = parser.parse_args()
    if args.index.is_symlink() or not args.index.is_file():
        parser.error("Use a regular exported index")
    if args.index.suffix.lower()==".jsonl":
        if args.action!="search" or not args.query or args.version!="all":
            parser.error("Line indices support search --query with optional --path")
        rows=[json.loads(s) for s in args.index.read_text(encoding="utf-8").split("\n") if s]
        hits=search_lines([r for r in rows if not args.path or r["src"]==args.path],args.query,args.top_k)
        print(json.dumps(dict(hit_count=len(hits),hits=hits),ensure_ascii=False))
        return
    kb = json.loads(args.index.read_bytes())
    if args.action == "search":
        if not args.query:
            parser.error("Use --query for search")
        engine = Retrieval(kb, args.ext, args.path, version=args.version)
        result, _ = engine.run(args.query, args.top_k)
    else:
        if not args.path and not args.chunk:
            parser.error("Specify --doc or --chunk")
        selected = [ch for ch in kb["chunks"] if (not args.chunk or ch["chunk_id"] == args.chunk)
                    and (not args.path or ch["rel_path"] == routes(kb).get(args.path))
                    and (not args.locator or args.locator == ch["locator"])]
        if not selected or (args.action == "cite" and len(selected) != 1):
            parser.error("No unique citable unit. Check paths and coordinates")
        result = selected
        if args.action == "cite":
            ch = selected[0]
            choices = [(cell, text) for cell,text in parts(ch) if not args.cell or cell == args.cell]
            if len(choices) != 1 or not choices[0][1].strip():
                parser.error("Select a non-empty --cell")
            cell, quote = choices[0]
            result = dict(file_path=ch["rel_path"], source_sha256=ch["sha256"], locator=ch["locator"],
                          version_role=ch["version_role"], verbatim_quote=quote)
            if cell:
                result["cell"] = cell
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
