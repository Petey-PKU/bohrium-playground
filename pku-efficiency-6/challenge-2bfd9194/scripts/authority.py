"""Directional local version evidence. Similarity alone never supplies a ruling."""
from collections import defaultdict
from pathlib import Path
import re

from integrity import strict_loads

CURRENT = "canonical_current"
OLD = "superseded_or_retracted"
ACTIVE = re.compile(r"(?i)\b(?:sole\s+)?(?:canonical|authoritative|current version|official version)\b|唯一现行|唯一权威|权威版本|现行正式版|唯一有效|现行版|现行文件|现行规程|有效版本|现行正本|正式生效|仅采用|唯一正本|当前有效|当前版本|唯一采用|唯一正式|定为正本|以此为准")
PAST = re.compile(r"(?i)\b(?:retract\w*|withdrawn|deprecated|superseded|obsolete|retired)\b|作废|撤回|已替代|已取代|废弃|失效|停用|废止|不再使用|已撤销|已过期")
FORWARD = re.compile(r"(?i)\b(?:supersedes?|replaces?|retracts?)\b|取代|替代|替换|代替|接替")
REVERSE = re.compile(r"(?i)\b(?:superseded|replaced)\s+by\b|被|由(?=[^，。；;]*?(?:取代|替代|替换|代替|接替))")
ALIAS = re.compile(r"(?i)\b(?:alias(?:es)?|redirect|copy of|duplicate of)\b|副本|别名|更名")
NEGATIVE = re.compile(r"(?i)\b(?:not|never|might|possibly|whether|if)\b|尚未|并非|不是|未被|是否|[?？]")


def mentions(text, paths):
    """Prefer full names. Never match a basename inside a different path or longer name."""
    spots = []
    for p in paths:
        for m in re.finditer(r"(?<![\w./-])" + re.escape(p) + r"(?![\w/-]|\.[\w])", text, re.ASCII):
            spots.append((m.start(), p, m.end()))
    # Strip only actual matches so verbs in filenames can't become authority evidence.
    return sorted(spots)


def _roles(text, names):
    if NEGATIVE.search(text):
        return []
    spots = mentions(text, names)
    if not spots:
        return []
    clean = list(text)
    for start, _, end in spots:
        clean[start:end] = " " * (end - start)
    clean = "".join(clean)
    if ALIAS.search(clean):
        return []
    if len(spots) == 1:
        if PAST.search(clean):
            return [(spots[0][1], OLD, None)]
        if ACTIVE.search(clean):
            return [(spots[0][1], CURRENT, None)]
        return []
    # 由新稿替换旧稿 puts both names to the right of 由. Only reverse a predicate between names.
    rev = REVERSE.search(clean, spots[0][2], spots[-1][0])
    op = rev or FORWARD.search(clean, spots[0][2], spots[-1][0])
    if not op:
        return []
    left = [p for pos, p, _ in spots if pos < op.start()]
    right = [p for pos, p, _ in spots if pos > op.start()]
    winners, older = (right, left) if rev else (left, right)
    if len(winners) != 1 or not older:
        return []
    return [(winners[0], CURRENT, None)] + [(p, OLD, winners[0]) for p in older]


def infer(documents, notes, work_dir, issues):
    docs = {d["rel_path"]: d for d in documents if d.get("sha256") and not d["signals"]["disclosure_prohibited"]}
    by_name, by_hash = defaultdict(list), defaultdict(list)
    for p, d in docs.items():
        by_name[d["filename"]].append(p)
        by_hash[d["sha256"]].append(p)
    names = {n: ps[0] for n, ps in by_name.items() if len(ps) == 1}
    names.update({p: p for p in docs if "/" in p or len(by_name[p]) == 1})
    votes, roles = defaultdict(list), {}
    for p, d in docs.items():
        marker = d["signals"].get("internal_status")
        if marker in (CURRENT, "superseded_or_draft"):
            loc = d["metadata_provenance"].get("status_marker", {}).get("source_locator", "")
            roles[p] = dict(role=CURRENT if marker == CURRENT else OLD, source="P2_internal_marker", evidence=f"{p}[{loc}]")
    lookup = {p: {u["locator"]: u["text"] for u in d["units"]}
              for p, d in docs.items() if d["signals"]["is_admin_or_note_file"]}
    for note in notes:
        f = note["file"]
        if f not in docs or not docs[f]["signals"]["is_admin_or_note_file"]:
            continue
        text = lookup[f].get(note["locator"], note["excerpt"])
        for clause in re.split(r"[;\n；。]|\.\s+", text[:4096]):
            if any(mentions(clause, [n]) for n, paths in by_name.items() if len(paths) > 1):
                issues.append(f"Ambiguous basename in {f}[{note['locator']}]")
                continue
            for name, role, successor in _roles(clause, names):
                p = names[name]
                if p != f:
                    votes[p].append((role, names.get(successor), f"{f}[{note['locator']}]"))
    for p, values in votes.items():
        choices = {v[0] for v in values}
        targets = {v[1] for v in values if v[1]}
        # A version in the middle of a chain can replace another AND later be retired.
        if (len(targets) == 1 and all(v[1] or v[0] == CURRENT for v in values)
                and all(any(x[1] == p and x[2] == ref for vv in votes.values() for x in vv)
                        for role, _, ref in values if role == CURRENT)):
            choices = {OLD}
        conflict = len(choices) != 1 or len(targets) > 1
        roles[p] = dict(role="conflict" if conflict else next(iter(choices)), source="P1_admin_note",
                        evidence="; ".join(dict.fromkeys(v[2] for v in values)))
        if len(targets) == 1 and not conflict:
            roles[p]["superseded_by"] = next(iter(targets))
    for p in list(roles):
        seen, cur = set(), p
        while cur in roles and roles[cur].get("superseded_by"):
            if cur in seen:
                for item in seen:
                    roles[item]["role"] = "conflict"
                    roles[item].pop("superseded_by", None)
                break
            seen.add(cur)
            cur = roles[cur]["superseded_by"]

    overlay = Path(work_dir) / "version_decisions.json" if work_dir else None
    if overlay and overlay.is_file():
        try:
            if overlay.is_symlink():
                raise ValueError
            data = strict_loads(overlay.read_bytes())
            rows = data if isinstance(data, list) else data["version_decisions"]
            pending = {}
            for row in rows:
                chosen, prev = row["canonical"], row.get("supersedes", [])
                m = re.fullmatch(r"(.+)\[([^\]]+)\]", row["evidence"])
                if not m or m[1] not in docs or chosen not in docs or not isinstance(prev, list) or chosen in prev:
                    raise ValueError
                source = docs[m[1]]
                lines = [u["text"] for u in source["units"] if u["locator"] == m[2]]
                if len(lines) != 1 or not source["signals"]["is_admin_or_note_file"]:
                    raise ValueError
                text = lines[0]
                referenced = {names[n] for _, n, _ in mentions(text, names)}
                if not set(prev + [chosen]) <= referenced or ALIAS.search(text) or NEGATIVE.search(text):
                    raise ValueError
                if not (ACTIVE.search(text) or FORWARD.search(text) or REVERSE.search(text) or re.search("批准|采用|approved|designated", text, re.I)):
                    raise ValueError
                for p in prev + [chosen]:
                    role = CURRENT if p == chosen else OLD
                    existing = roles.get(p, {})
                    if (p != chosen and (existing.get("superseded_by") not in (None, chosen)
                                         or pending.get(p, {}).get("superseded_by") not in (None, chosen))
                            or existing.get("source") == "P1_admin_note" and existing.get("role") != role
                            or p in pending and pending[p]["role"] != role):
                        raise ValueError
                    pending[p] = dict(role=role, source="adjudicated_overlay", evidence=row["evidence"])
                    if p != chosen:
                        pending[p]["superseded_by"] = chosen
            roles.update(pending)
        except (OSError, KeyError, ValueError, TypeError, AttributeError):
            issues.append("Invalid or contradictory version_decisions.json ignored. Check evidence path and locator.")

    # A renamed copy cannot launder an obsolete text or displace an explicit P1 target.
    for group in by_hash.values():
        if len(group) < 2:
            continue
        rulings = [p for p in group if p in roles and roles[p]["source"] != "P2_internal_marker"]
        if not rulings:
            continue
        target = sorted(rulings)[0]
        if len({roles[p]["role"] for p in rulings}) > 1:
            for p in group:
                roles[p] = dict(role="conflict", source="duplicate_disagreement", evidence=", ".join(rulings))
        else:
            for p in group:
                if p != target:
                    roles[p] = dict(role=roles[target]["role"], source="exact_duplicate", canonical_path=target,
                                    evidence=roles[target]["evidence"])
    return roles
