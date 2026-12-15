"""Dispatch explicit workorder paths and provisional placements for the safe runner."""
from collections import defaultdict
from pathlib import Path
import re

from catalog import COPY, LINK
from fixed import fixed_inventory

ACTIONS = [
    ("quarantine", r"quarantine|隔离"),
    ("extract_archive", r"unpack|extract(?!\s+(?:key|meta|data|field|value|content|the value))|解压|解包"),
    ("alias", r"\balias(?:es)?\b|pointer|别名|指针"),
    ("restore", r"restore|recover|repair|恢复|还原|修复|补回|补齐|找回"),
    ("copy", r"copy|organize|archive|preserve|place|stage|store|move|复制|拷贝|整理|归档|入库|保留|放入|存入|归入|放到|存放|迁移|收录|转存|另存|移到|移至|存为|放在|→|⇒|->"),
]
ACT = re.compile("(?i)" + "|".join(x for _, x in ACTIONS))
DENY = re.compile(r"(?i)\b(?:do not|never|must not|don't|cannot|example|optional|unless|without)\b|禁止|不允许|别将|不得|严禁|不准|不要|可选|举例|示例|不可|无需|切勿|请勿")
DEST = re.compile(r"(?i)\b(?:in|into|to|under|as|at|inside)\b|→|⇒|->|到|至|为|下|入|存放|存于|放在|归档|移往|目标")
QUOTED = re.compile(r"""`([^`\n]+)`|“([^”\n]+)”|「([^」\n]+)」|\x22([^\x22\n]+)\x22|\x27([^\x27\n]+)\x27""")
BARE = re.compile(r"""(?:[/\w@+#~.-]+?\.[a-zA-Z0-9]{1,10}|[/\w@+#~.-]+?/)(?=$|[\s,，、。:：;；)）\]的到至在和与及从作为下内，恢复还归隔放移解]|\.(?:\s|$))""")
NEG_OP = re.compile(r"(?i)\b(?:copy|move|export|publish|transfer|retain|archive|include|ingest)\b|复制|转存|拷贝|导出|归档|入库|外发|公开|保存|分发")


def resolve(names, raw):
    raw = raw.removeprefix("/input/").removeprefix("./")
    if "/" in raw:
        return raw if raw in names else None
    hits = [p for p in names if Path(p).name == raw]
    return hits[0] if len(hits) == 1 else None


def tokens(line, names):
    """Preserve literal names, spaces and case. Bare paths support simple names only."""
    masked = list(line)
    found = []
    for m in QUOTED.finditer(line):
        masked[m.start():m.end()] = " " * len(m[0])
        raw = next(s for s in m.groups() if s is not None)
        if not re.fullmatch(r"0[0-7]{3}|(?:\.[a-zA-Z0-9]+)", raw):
            found.append((m.start(), m.end(), raw))
    for m in BARE.finditer("".join(masked)):
        raw = re.split(r"请将|把|将|从|及|和|与|恢复|保留|归档|放到|复制|为|至|到|入|在|对|为|由|解压|隔离", m[0])[-1]
        if raw and not re.fullmatch(r"\.[A-Za-z0-9]+|[0-9.]+", raw):
            found.append((m.end()-len(raw), m.end(), raw))
    return [(start, end, val, resolve(names, val)) for start, end, val in sorted(found)]


def prose(audit):
    work = audit["workorder"]
    docs = {d["rel_path"]:d for d in audit["documents"]}
    names = set(docs)
    denied, requests, review = set(), [], []
    for number, line in enumerate(work["task_md"].splitlines(), 1):
        # Keep references across short negative asides, e.g. “do not trust dates. Copy BOTH to…”.
        prev = []
        line = re.sub(r"([,，])\s*(?=[`“][^`”]+[`”]\s*(?:->|⇒|→))", "；", line)
        line = re.sub(r"([,，])\s*从(?=\s*[`“][^`”]+[`”]\s*(?:恢复|还原|复制))", " 从", line) if (
            len([t for t in tokens(line, names) if t[3]]) == 1) else line
        for clause in re.split(r"[；;。]|\.\s+(?=[A-Z])|[,，]\s*(?=(?:并|再|同时|然后|另|请)?(?:将|把|从|复制|恢复|还原|隔离|解压|归档|禁止|不得|不要|严禁|请勿|(?:never|do not|copy|restore|archive|unpack)\b))", line, flags=re.I):
            ts = tokens(clause, names)
            current = list(dict.fromkeys(t[3] for t in ts if t[3]))
            sources = current or prev
            if current:
                prev = current
            masked = QUOTED.sub(" ", clause)
            negative = DENY.search(masked)
            positive = masked[:negative.start()] if negative else masked
            if negative and NEG_OP.search(masked[negative.end():]) and not ACT.search(positive):
                if not re.search("(?i)example|optional|示例|可选", negative[0]):
                    denied.update(s for s in sources if not docs[s]["signals"].get("forbidden_destinations"))
            if not sources or not ACT.search(positive):
                continue
            # Avoid taking a forbidden target for a positive action in a previous sentence.
            if negative:
                original = DENY.search(clause)
                ts = [t for t in ts if original and t[0] < original.start()]
            kind = next((op for op, pattern in ACTIONS if re.search(pattern, positive, re.I)), None)
            targets = []
            for start, end, val, src in ts:
                if src or val.startswith("/input/") or val in ("task.md", "case.json"):
                    continue
                p = val.removeprefix("/app/output/").removeprefix("./")
                if not p or p.startswith("/") or ".." in p.split("/") or not (
                    "/" in p or "." in p or DEST.search(clause[max(0,start-10):start])):
                    continue
                if p in ("result.json", "handover_report.md", "library_manifest.json", "operations_log.json"):
                    continue
                targets.append((start, p))
            if not targets:
                if len([t for t in ts if t[3]])==2 and len(current)==2 and DEST.search(positive) and kind in ("copy","restore"):
                    # A relative output path may be identical to another input's name.
                    first, second = [t for t in ts if t[3]][:2]
                    if DEST.search(clause[first[1]:second[0]]) and not second[2].startswith("/input/"):
                        targets.append((second[0],second[2]))
                        sources = [first[3]]
                if not targets:
                    continue
            directories = [d for _, d in targets if d.endswith("/")]
            if len(targets) == 1:
                dst = targets[0][1]
            elif len(directories) == 1:
                dst = directories[0]
            elif kind == "alias" and len([d for _,d in targets if d.endswith(".json")]) == 1:
                dst = next(d for _,d in targets if d.endswith(".json"))
            else:
                review.append(f"task.md[L{number}] 多个目标待核对")
                continue
            if (kind in ("copy","quarantine","restore") and not dst.endswith("/") and not Path(dst).suffix
                    and (len(sources)>1 or re.search(r"(?i)目录|文件夹|folder|directory",positive))):
                dst += "/"
            if kind == "alias" and len(sources) > 1:
                candidates = [s for s in sources if audit["version_authority"].get(s, {}).get("canonical_path")]
                sources = candidates or sources[:1]
            for src in sources:
                target = dst
                if kind == "extract_archive":
                    target = dst.rstrip("/")
                elif dst.endswith("/"):
                    target = dst + Path(src).name + (".alias.json" if kind == "alias" else "")
                requests.append(dict(op=kind, src=src, dst=target, rule=f"task.md[L{number}]"))
    return requests, denied, review


def skip(src, reason, recovery):
    return dict(op="skip", src=src, reason=reason, recovery=recovery)


def build(audit, patch, issues):
    docs = {d["rel_path"]:d for d in audit["documents"]}
    roles, wo = audit["version_authority"], audit["workorder"]
    wishes, denied, pending = prose(audit)
    issues.extend(pending)
    overrides = patch.get("operations", [])
    if not isinstance(overrides, list):
        issues.append("operations 需要数组")
        overrides = []
    explicit, generated, manual = defaultdict(list), defaultdict(list), defaultdict(list)
    extra = []
    sequence = {}
    for group, (requests, bucket) in enumerate([(wo["required_operations"], explicit), (wishes, generated), (overrides, manual)]):
        for index, r in enumerate(requests):
            if not isinstance(r, dict) or not isinstance(r.get("op"), str):
                issues.append("无效操作，检查 op")
                continue
            item = dict(r)
            op = item["op"]
            if op == "bundle_archive":
                extra.append(dict(op=op, src_dir=item.get("src_dir", item.get("src")), dst=item.get("dst")))
                continue
            if op in ("search", "kb_search", "index", "build_index"):
                continue
            if op == "render_preview":
                extra.append(dict(op=op, file=item.get("file", item.get("src")), out_dir=item.get("out_dir", "previews")))
                continue
            src = item.get("src")
            if isinstance(src, str) and src not in docs:
                src = resolve(docs, src)
            if not isinstance(src, str) or src not in docs:
                if not (op == "alias" and any(w.get("dst") == item.get("dst") for w in wishes)):
                    issues.append(f"未定位操作来源 {op} {item.get('src')}")
                continue
            if op not in COPY | LINK | {"skip", "extract_archive"}:
                issues.append(f"{src} 操作不支持 {op}")
                continue
            item["src"] = src
            dest = item.get("dst")
            if op != "skip":
                if not isinstance(dest, str) or not dest.strip():
                    issues.append(f"{src} 缺少目标")
                    continue
                if item.get("canonical") is not None and not isinstance(item["canonical"],str):
                    issues.append(f"{src} 别名目标应为路径")
                    continue
                if dest.endswith("/") and op != "extract_archive":
                    item["dst"] = dest + Path(src).name
                elif op == "extract_archive":
                    item["dst"] = dest.rstrip("/")
            bucket[src].append(item)
            sequence[id(item)] = (group,index)
    by_hash = defaultdict(list)
    for src, d in docs.items():
        if d["sha256"] and not d["signals"]["disclosure_prohibited"]:
            by_hash[d["sha256"]].append(src)

    decisions = []
    failures = {e["path"]: e for e in audit["exceptions"]}
    for src, doc in docs.items():
        sig, h = doc["signals"], doc["sha256"]
        role = roles.get(src, {})
        choices = explicit[src] or generated[src]
        # A patch may refine a prose route, but cannot revoke a structured obligation.
        if manual[src]:
            choices = explicit[src] + [m for m in manual[src] if not any(
                (m.get("dst"), m["op"]) == (e.get("dst"), e["op"]) for e in explicit[src])]
        err = failures.get(src, {})
        reason = doc.get("extract_error") or err.get("code") or "Access or disclosure restricted"
        recovery = err.get("recovery_action") or "Obtain authorization or a verified readable source."
        owner_ok = sig.get("owner_archive_only") and all(
            r["op"] in ("copy", "restore") and any(
                w.get("dst") == r.get("dst") and w["op"] in ("restore","copy")
                for w in explicit[src] + generated[src]) for r in choices) and choices
        if sig.get("copy_prohibited") or src in denied or not h or (sig["disclosure_prohibited"] and not owner_ok):
            decisions.append(skip(src, "禁止复制或披露" if src in denied or sig.get("copy_prohibited") else reason, recovery))
            continue
        damaged = doc["extraction_status"] in ("failed", "blocked") or doc["magic_mismatch"]
        if not choices:
            group = by_hash[h]
            dest = role.get("canonical_path")
            if not dest and len(group) > 1:
                dest = min(group, key=lambda p: (not (explicit[p] or generated[p] or manual[p]),
                            not roles.get(p, {}).get("source") == "P1_admin_note", p))
            if damaged:
                choices = [dict(op="quarantine", src=src, dst="quarantine/" + src)]
            elif dest and dest != src and dest not in denied and role.get("role") != "conflict":
                targets = [(p,a["dst"]) for p in group for a in explicit[p]
                           if a["op"] in COPY-{"quarantine"}]
                if fixed_inventory(wo) and len(targets)==1 and targets[0][0]==dest:
                    choices = [dict(op="reuse",src=src,dst=targets[0][1],canonical_src=dest,
                                    rule="verified duplicate of fixed placement")]
                else:
                    choices = [dict(op="alias", src=src, dst="library/aliases/" + src + ".alias.json", primary=dest)]
            else:
                folder = {"canonical_current":"current", "superseded_or_retracted":"history",
                          "conflict":"review"}.get(role.get("role"), "admin" if sig["is_admin_or_note_file"] else "materials")
                choices = [dict(op="copy", src=src, dst="library/" + folder + "/" + src, rule="default")]
        if any(r["op"] == "redirect" for r in choices) and not any(r["op"] in COPY for r in choices):
            choices.append(dict(op="copy", src=src, dst="library/history/" + src))
        for r in choices:
            if damaged and r["op"] == "extract_archive":
                issues.append(f"{src} 归档异常，未解包")
                r = dict(op="quarantine", src=src, dst="quarantine/"+src)
            if r["op"] in {"skip","quarantine"}:
                r.setdefault("reason", reason if damaged else "Workorder restriction")
                r.setdefault("recovery", recovery)
            decisions.append(r)

    placements = {r["src"]:r["dst"] for r in decisions if r["op"] in COPY - {"quarantine"}}
    for r in decisions:
        if r["op"] not in LINK:
            continue
        src = r["src"]
        target = r.get("canonical") or r.pop("primary", None) or roles.get(src, {}).get("canonical_path")
        if not target:
            candidates = [p for p in by_hash[docs[src]["sha256"]] if p != src and p in placements]
            if len(candidates) == 1:
                target = candidates[0]
        if isinstance(target, str):
            r["canonical"] = placements.get(target, target)
    # Requested order decides a collision. Directory enumeration order is not authority.
    decisions.sort(key=lambda r: sequence.get(id(r), (3,0)))
    return decisions + extra
