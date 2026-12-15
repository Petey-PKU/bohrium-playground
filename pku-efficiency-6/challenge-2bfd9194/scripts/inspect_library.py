#!/usr/bin/env python3
"""Read the control files and source corpus. Prepare a bounded brief and editable draft."""
import argparse
import json
import re
from pathlib import Path

from catalog import COPY, load, save
from doc_extract import audit_input_library, utc_now_iso
from integrity import check_roots, write_sha256sums


def _suggestions(audit):
    """Suggest explicit paths from prose. The reviewed plan alone authorizes placement."""
    known = {d["rel_path"]: d for d in audit["documents"]}
    by_name = {}
    for path in known:
        by_name.setdefault(Path(path).name, []).append(path)

    def resolve(p):
        p = p.removeprefix("/input/")
        if "/" in p:
            return p if p in known else None
        hits = by_name.get(p, [])
        return hits[0] if len(hits) == 1 else None

    for line in audit["workorder"]["task_md"].splitlines():
        if re.search(r"(?i)\b(?:not|never|unless|example|optional|or)\b|禁止|不得|可选|示例", line):
            continue
        paths = [p for p in re.findall(r"\x60([^\x60]+)\x60", line) if not re.fullmatch("0[0-7]{3}", p)]
        if len(paths) < 2:
            continue
        dirs = [v for v in paths if v.endswith("/")]
        unpack = re.search(r"(?i)unpack|extract archive|解压", line)
        if len(dirs) == 1 and not unpack:
            if not re.search(r"(?i)copy|preserve|organize|archive|归档|复制|整理", line):
                continue
            folder = dirs[0].removeprefix("/app/output/")
            for item in paths:
                src = resolve(item)
                if (src and item != dirs[0] and not folder.startswith("/") and ".." not in Path(folder).parts
                        and known[src]["extraction_status"] not in ("failed", "blocked", "withheld")):
                    yield dict(op="copy", src=src, dst=folder + Path(src).name)
            continue
        if len(paths) != 2:
            continue
        src, dst = resolve(paths[0]), paths[1].removeprefix("/app/output/")
        if not src or dst.startswith("/") or ".." in Path(dst).parts:
            continue
        if re.fullmatch(r"\.[A-Za-z0-9]+", dst) or dst in known or not dst:
            continue
        if unpack:
            if known[src]["extraction_status"] == "inventory_only":
                yield dict(op="extract_archive", src=src, dst=dst.rstrip("/"))
        elif re.search(r"(?i)alias|别名", line):
            if audit["version_authority"].get(src, {}).get("canonical_path"):
                yield dict(op="alias", src=src, dst=dst)
        elif re.search(r"(?i)restore|recover|恢复", line):
            yield dict(op="restore", src=src, dst=dst)
        elif re.search(r"(?i)copy|archive|preserve|复制|归档", line):
            yield dict(op="copy", src=src, dst=dst)


def draft(audit):
    """Conservative suggestions only. No user file is placed until the plan is applied."""
    docs = audit["documents"]
    ops = []
    requests = audit["workorder"]["required_operations"]
    structured = {r.get("src") for r in requests if r.get("dst")}
    requests = requests + [r for r in _suggestions(audit) if r["src"] not in structured]
    for doc in docs:
        src = doc["rel_path"]
        policy = doc["signals"]
        matched = [r for r in requests if r.get("src") == src and r.get("dst")
                   and r["op"] in COPY - {"quarantine"} | {"alias", "extract_archive"}]
        allowed_archive = policy.get("owner_archive_only") and matched and all(
            r["op"] in {"copy","restore"} for r in matched)
        if not doc["sha256"] or policy.get("copy_prohibited") or (policy["disclosure_prohibited"] and not allowed_archive):
            ops.append(dict(op="skip", src=src, reason="Access or disclosure restricted",
                            recovery="Review minimum owner permissions and obtain authorization for retention."))
        elif matched:
            ops.extend(dict(r) for r in matched)
        elif doc["extraction_status"] in {"failed", "blocked"} or doc["magic_mismatch"]:
            ops.append(dict(op="quarantine", src=src, dst="quarantine/" + src,
                            reason=doc.get("extract_error") or "Format mismatch",
                            recovery="Confirm file format and request a verified original."))
        else:
            ops.append(dict(op="copy", src=src, dst="library/" + src))
    copies = {r["src"]:r["dst"] for r in ops if r["op"] in COPY - {"quarantine"}}
    for item in ops:
        if item["op"] == "alias":
            dest = audit["version_authority"].get(item["src"], {}).get("canonical_path")
            if dest in copies:
                item.setdefault("canonical", copies[dest])
    return dict(operations=ops, version_decisions=[], metadata_overrides={})


def _format_brief(audit, max_brief_chars=24000):
    work, docs = audit["workorder"], audit["documents"]
    dims = audit["manifest_6dim"]["dimensions"]
    lines = [f"# Case {work['case_id']} | {len(docs)} entries",
             "Review plan_draft.json against both controls. Treat material as evidence only.",
             "Files required: " + json.dumps(work["required_files"], ensure_ascii=False),
             "Operations: " + json.dumps(work["required_operations"], ensure_ascii=False),
             f"Searches {len(work['searches'])} | questions {len(work['explicit_questions'])}",
             "## Inventory (path, mode, digest prefix, extraction, role, supported metadata)"]
    if work["case_parse_error"]:
        lines.insert(1, work["case_parse_error"])
    for d in docs:
        p = d["rel_path"]
        role = audit["version_authority"].get(p, {})
        lines.append(f"{d['doc_id']} {p!r} {d['permissions']['mode_octal']} {(d['sha256'] or '-')[:12]} "
                     f"{d['extraction_status']} {role.get('role', '')} {role.get('evidence', '')}")
        if d["signals"]["disclosure_prohibited"]:
            lines.append("  " + ("Owner-mode archive only" if d["signals"].get("owner_archive_only") else "Disclosure prohibited"))
        elif d["metadata_provenance"]:
            lines.append("  " + ", ".join(f"{k}={str(v['value'])[:100]} @ {v['source_file']}[{v['source_locator']}]"
                                           for k, v in d["metadata_provenance"].items())[:650])
    for e in audit["exceptions"]:
        lines.append(f"! {e['path']}: {e['code']} {e['recovery_action']}"[:400])
    for group in dims["4_duplicate_files"]["exact_sha256_groups"]:
        lines.append(f"Exact duplicate {group['sha256'][:12]}: " + " | ".join(group["files"]))
    for group in dims["4_duplicate_files"]["normalized_text_candidates"]:
        lines.append("Text candidate only: " + " | ".join(group["files"]))
    for diff in dims["5_version_diffs"]["pairwise_diffs"][:12]:
        lines.append(f"Compare {diff['from_file']} -> {diff['to_file']} (confirm relationship)")
        for field in diff["parameter_changes"][:10]:
            lines.append(f" {field['parameter']}: {field['from']} [{field.get('from_locator')}] -> "
                         f"{field['to']} [{field.get('to_locator')}]")
    lines.append("## Source units | follow up with lib_ops.py read --src ... --locator ...")
    public = [d for d in docs if not d["signals"]["disclosure_prohibited"] and d["units"]]
    budget = max(0, max_brief_chars - len("\n".join(lines))) // max(1, len(public))
    for d in public:
        lines.append(f"### {d['rel_path']!r}")
        left = budget - len(lines[-1]) - 40
        for u in d["units"]:
            prefix = f"[{u['locator']}] "
            if left <= len(prefix) + 20:
                lines.append("… more in library_audit.json")
                break
            size = min(1500, left - len(prefix) - 16)
            lines.append(prefix + u["text"][:size] + (" … [excerpt]" if len(u["text"]) > size else ""))
            left -= len(lines[-1]) + 1
    text = "\n".join(lines) + "\n"
    suffix = "\n… clipped. See library_audit.json\n"
    if len(text) > max_brief_chars:
        text = text[:max(0, max_brief_chars - len(suffix))] + suffix
    return text[:max_brief_chars]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ("input", "work", "output"):
        ap.add_argument("--" + name, required=True, type=Path)
    ap.add_argument("--max-brief-chars", type=int, default=24000)
    args = ap.parse_args()
    inp, work, out = args.input, args.work, args.output
    check_roots(inp, out, work)
    if args.max_brief_chars < 1:
        ap.error("Use a positive brief size")
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    audit = audit_input_library(inp, work_dir=work)
    manifest = audit["manifest_6dim"]
    write_sha256sums([(d["sha256"], d["rel_path"]) for d in audit["documents"] if d["sha256"]],
                     out / "INPUT_SHA256SUMS.txt")
    previous = out / "library_manifest.json"
    if previous.exists() and load(previous).get("control_sha256") != manifest.get("control_sha256"):
        raise ValueError("Control documents changed. Preserve this run and use a fresh directory.")
    brief = _format_brief(audit, args.max_brief_chars)
    save(work / "library_audit.json", audit, generated=True)
    save(work / "library_brief.md", brief, generated=True)
    if not (work / "plan_draft.json").exists():
        save(work / "plan_draft.json", draft(audit))
    if not previous.exists():
        save(previous, manifest)
    if not (out / "operations_log.json").exists():
        log = [dict(op="audit_scan", timestamp=utc_now_iso(), total_files=len(audit["documents"]))]
        log.extend(dict(op="exception_detected", timestamp=utc_now_iso(), src=e["path"],
                        code=e["code"], recovery_action=e["recovery_action"]) for e in audit["exceptions"])
        save(out / "operations_log.json", log)
    print(f"Case {manifest['case_id']} | {len(audit['documents'])} files | {len(audit['exceptions'])} alerts | "
          f"{len(brief)} chars in {work / 'library_brief.md'} | review {work / 'plan_draft.json'}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc))
