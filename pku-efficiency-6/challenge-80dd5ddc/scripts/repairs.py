"""Non-destructive, repeatable KB repairs with materialized index routing."""
from __future__ import annotations

import json
import os
import re
from argparse import Namespace
from pathlib import Path
import shutil
import stat
import tempfile

from doc_extract import audit_input_library, sha256_file, utc_now_iso
from integrity import atomic_write, safe_output, strict_loads, verify_inputs

RESERVED = {"result.json", "evidence_map.json", "library_manifest.json", "kb_index.json", "qa_report.md",
            "operations_log.json", "operations-log.json", "citation_audit.json", "input_sha256sums.txt",
            "sha256sums.txt", "replay_verify.py", "search_kb.py", "answers.json", "search_results.json"}


def dump(dst, obj):
    atomic_write(dst, json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def read(out, name):
    return strict_loads(safe_output(out, name).read_bytes())


def read_log(out):
    ops = read(out, "operations_log.json")
    if not isinstance(ops, list) or any(not isinstance(r, dict) or not isinstance(r.get("op"), str) for r in ops):
        raise ValueError("Invalid operation log")
    return ops


def _admit(docs, path, copy=False):
    d = docs.get(path)
    if not d or not d["sha256"] or not d["permissions"]["effective_readable"]:
        raise ValueError("Source missing or unreadable")
    if copy and d["signals"].get("copy_prohibited"):
        raise ValueError("Copy forbidden by workorder")
    if d["signals"]["disclosure_prohibited"] and not (copy and d["signals"].get("owner_archive_only")):
        raise ValueError("Disclosure not authorized")
    return d


def _intent(audit, specs, copies):
    op, src, dst = (specs[k] for k in ("op", "src", "dst"))
    docs = {d["rel_path"]: d for d in audit["documents"]}
    source = _admit(docs, src, op == "copy")
    if any(dst==p or dst.startswith(p.rstrip("/")+"/") for p in source["signals"].get("forbidden_destinations",[])):
        raise ValueError("Destination forbidden by workorder")
    if dst.split("/")[0].casefold() in RESERVED or dst in docs and (op == "alias" or dst != src):
        raise ValueError("Reserved or shadowed destination")
    sha = source["sha256"]
    row = dict(op=op, src=src, dst=dst, src_sha256=sha, status="ok")
    if op == "copy":
        # Preserve the owner's read/write bits, never add public permissions or executability.
        mode = source["permissions"]["stat_mode"] & 0o600
        if not mode & 0o400:
            raise ValueError("Owner-read required for recovery")
        row.update(dst_sha256=sha, sha256_verified=True, dst_mode=mode, indexed_source=src)
        return row, None
    ns, canonical = specs["canonical_namespace"], specs["canonical_target"]
    if ns not in ("output", "input") or (ns == "output" and dst == canonical):
        raise ValueError("Invalid alias namespace or loop")
    target = canonical if ns == "input" else copies.get(canonical)
    if target == src:
        raise ValueError("Self alias is not a repair")
    other = _admit(docs, target)
    if audit["version_authority"].get(target, {}).get("source") == "exact_duplicate":
        raise ValueError("Target is a mirror. Select the adjudicated canonical path.")
    target_sha = other["sha256"]
    same = sha == target_sha
    if not same:
        roles = audit["version_authority"]
        if (roles.get(src, {}).get("superseded_by") != target or
                roles.get(target, {}).get("role") != "canonical_current"):
            raise ValueError("Redirect requires adjudicated supersession to the target")
    row.update(canonical_namespace=ns, canonical_target=canonical, canonical_sha256=target_sha,
               indexed_source=target, exact_byte_match=same)
    return row, _pointer(row)


def _pointer(row):
    same = row["exact_byte_match"]
    return dict(type="research_kb_alias_pointer", original_src=row["src"], original_sha256=row["src_sha256"],
                alias_kind="exact_byte_duplicate" if same else "administrative_redirect",
                canonical_target=row["canonical_target"], canonical_namespace=row["canonical_namespace"],
                canonical_sha256=row["canonical_sha256"], exact_byte_match=same)


def _installed(out, row):
    if row["op"] == "alias":
        actual = read(out, row["dst"])
        if actual != _pointer(row) or actual["exact_byte_match"] is not row["exact_byte_match"]:
            raise ValueError("Alias pointer mismatch")
    elif row["op"] == "copy":
        dst = safe_output(out, row["dst"])
        if sha256_file(dst) != row["dst_sha256"] or stat.S_IMODE(dst.stat().st_mode) != row["dst_mode"]:
            raise ValueError("Recovered file bytes or mode changed")
    else:
        raise ValueError("Unknown repaired route")


def check_route(out, kb, requested):
    """Recheck just the requested output path before using a stored route offline."""
    rows = {e["dst"]: e for e in kb.get("repairs", [])}
    if requested not in rows:
        return
    row = rows[requested]
    _installed(out, row)
    source, sha = row["src"], row["src_sha256"]
    if row["op"] == "alias":
        source, sha = row["canonical_target"], row["canonical_sha256"]
        if row["canonical_namespace"] == "output":
            cp = rows.get(source)
            if not cp or cp["op"] != "copy" or cp["dst_sha256"] != sha:
                raise ValueError("Missing output-backed route")
            _installed(out, cp)
            source = cp["src"]
        elif row["canonical_namespace"] != "input":
            raise ValueError("Unknown pointer namespace")
    docs = {d["rel_path"]: d for d in kb["documents"]}
    if source != row["indexed_source"] or docs[source]["sha256"] != sha:
        raise ValueError("Inconsistent index route")


def check_repairs(out, ops, audit):
    """Recompute both ends from trusted sources. Replay does not trust log status alone."""
    copies, generated = {}, {}
    for entry in ops:
        if entry["op"] not in ("copy", "alias") or entry.get("status") != "ok":
            continue
        row, _ = _intent(audit, entry, copies)
        rel = row["dst"]
        if any(type(entry.get(k)) is not type(v) or entry[k] != v for k,v in row.items()):
            raise ValueError("Inconsistent repair log")
        if rel in generated and generated[rel] != row:
            raise ValueError("Conflicting repairs")
        _installed(out, row)
        if row["op"] == "copy":
            copies[rel] = row["src"]
        generated[rel] = row
    return list(generated.values())


def repair(args, audit=None):
    inp, out = Path(args.input).resolve(), Path(args.output).resolve()
    ops = read_log(out)
    kind = args.cmd[3:]
    specs = dict(op=kind, src=args.src, dst=args.dst)
    try:
        dst = safe_output(out, args.dst)
        if audit is None:
            audit = audit_input_library(inp, work_dir=Path(args.work).resolve() if args.work else None)
        if verify_inputs(audit, out):
            # The requested files may be precisely what is missing before repair.
            basic = dict(audit, workorder={**audit["workorder"], "required_files": []})
            if verify_inputs(basic, out):
                raise ValueError("Stale corpus inventory; re-index before repair")
        kb, manifest = read(out, "kb_index.json"), read(out, "library_manifest.json")
        if kb["version_authority"] != audit["version_authority"]:
            raise ValueError("Version decisions changed; re-index before repair")
        prior = check_repairs(out, ops, audit)
        if kind == "alias":
            specs.update(canonical_target=args.canonical, canonical_namespace=args.namespace)
        row, pointer = _intent(audit, specs, {e["dst"]:e["src"] for e in prior if e["op"] == "copy"})
        if any(e["dst"] == args.dst and e != row for e in prior):
            raise ValueError("Destination already assigned")
        if dst.exists():
            if pointer:
                if read(out, args.dst) != pointer:
                    raise ValueError("Alias collision")
            elif sha256_file(dst) != row["src_sha256"] or stat.S_IMODE(dst.stat().st_mode) != row["dst_mode"]:
                raise ValueError("Recovery collision")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if pointer:
                dump(dst, pointer)
            else:
                with tempfile.TemporaryDirectory(dir=dst.parent) as td:
                    tmp = Path(td) / "payload"
                    shutil.copyfile(inp / args.src, tmp)
                    if sha256_file(tmp) != row["src_sha256"]:
                        raise ValueError("Source changed during copy")
                    tmp.chmod(row["dst_mode"])
                    os.replace(tmp, dst)
        if row in prior:
            return row
        ops.append(dict(row, timestamp=utc_now_iso()))
        projection = check_repairs(out, ops, audit)
        dump(out / "operations_log.json", ops)
        dump(out / "kb_index.json", dict(kb, repairs=projection))
        dump(out / "library_manifest.json", dict(manifest, repairs=projection))
        return row
    except (ValueError, OSError, KeyError, TypeError) as exc:
        ops.append(dict(specs, timestamp=utc_now_iso(), status="failed", error=type(exc).__name__,
                        recovery_action="Check authorization, input bytes, exact paths and destination collision. Retry safely."))
        dump(out / "operations_log.json", ops)
        raise


def instructions(audit):
    """Resolve complete explicit repair clauses only. Never infer a write from source text."""
    wo = audit["workorder"]
    docs = {d["rel_path"]: d for d in audit["documents"]}
    rules = [dict(op) for op in wo["required_operations"]]
    for clause in re.split(r"[;；。\n]|\.\s+|[,，]\s*(?=(?:不得|禁止|不要|请勿|严禁|never|do not|must not))", wo["task_md"], flags=re.I):
        if re.search(r"(?i)\b(?:do not|never|optional|example|must not|no need|don't)\b|可选|示例|禁止|不得|不允许|无需|不要", clause):
            continue
        paths = [p.strip().removeprefix("/input/").removeprefix("/app/output/").removeprefix("./")
                 for p in re.findall(r"[`“\"]([^`”\"\n]+)[`”\"]", clause)]
        if not paths:
            continue
        inputs = list(dict.fromkeys(p for p in paths if p in docs))
        outputs = list(dict.fromkeys(p for p in paths if p not in docs and ("/" in p or "." in p)))
        if re.search("(?i)alias|别名|指针|redirect|重定向", clause) and re.search(
                "(?i)create|write|add|repair|build|make|link|保存|输出|创建|建立|写入|设为|生成|修复",clause):
            possible = [p for p in outputs if p.endswith(".alias.json")]
            if len(possible) == 1:
                outputs = possible
            if len(outputs) != 1:
                continue
            rule = dict(op="alias", dst=outputs[0])
            if len(inputs) == 2:
                a,b = inputs
                roles = audit["version_authority"]
                if roles.get(a, {}).get("role") == "canonical_current" and roles.get(a, {}).get("source") != "exact_duplicate":
                    a,b = b,a
                rule.update(src=a, canonical=b)
            elif len(inputs) == 1:
                info = audit["version_authority"].get(inputs[0], {})
                target = info.get("canonical_path") or info.get("superseded_by")
                if target:
                    rule.update(src=inputs[0],canonical=target)
        elif (len(inputs)==1 and len(outputs)==1 and
              re.search(r"(?i)\b(?:restore|copy|recover)\b|复制|拷贝|恢复|还原",clause)):
            rule = dict(op="copy", src=inputs[0], dst=outputs[0])
        else:
            continue
        prior = next((r for r in rules if r.get("dst") == rule["dst"]), None)
        if prior:
            for k, v in rule.items():
                prior.setdefault(k,v)
        else:
            rules.append(rule)
    return rules


def perform(inp, work, out, audit, additions):
    issues = []
    rules = instructions(audit)
    for patch in additions:
        if not isinstance(patch, dict) or not isinstance(patch.get("dst"), str) or not isinstance(patch.get("op"),str):
            issues.append("operations entries require op and dst")
            continue
        matched = next((r for r in rules if patch["dst"] == r.get("dst")), None)
        if matched:
            for k, v in patch.items():
                matched.setdefault(k, v)
        else:
            rules.append(patch)
    for rule in sorted(rules, key=lambda r: r["op"] == "alias"):
        kind = rule["op"]
        if kind not in ("alias","copy","restore","recover"):
            if kind not in ("index","reindex","build_index","rebuild_index","corpus_index","search","kb_search"):
                issues.append("Review custom operation " + kind)
            continue
        kind = "alias" if kind=="alias" else "copy"
        src, dst = rule.get("src"), rule.get("dst")
        canonical = rule.get("canonical", rule.get("canonical_target"))
        if any(not isinstance(v,str) or not v for v in [src,dst]+([canonical] if kind=="alias" else [])):
            issues.append("Specify src, dst and alias canonical for " + str(dst or kind))
            continue
        canonical = (canonical or "").removeprefix("/input/")
        prior = read_log(out)
        ns = rule.get("namespace", "output" if any(
            e.get("op")=="copy" and e.get("dst")==canonical and e.get("status")=="ok" for e in prior) else "input")
        a = Namespace(cmd="op-"+kind, input=inp, work=work, output=out, src=src, dst=dst, canonical=canonical, namespace=ns)
        try:
            row = repair(a, audit)
            check_route(out, read(out,"kb_index.json"), row["dst"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            issues.append(str(dst)+" "+(str(exc) if isinstance(exc, ValueError) else type(exc).__name__))
    return issues
