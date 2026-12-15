#!/usr/bin/env python3
"""Apply a source-checked repair plan or inspect exact authorized units."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

import archives
from catalog import (
    COPY, LINK, RESERVED, curate, direction, evidence, file_path, lineage, load,
    projections, require, save, search, source,
)
from doc_extract import audit_input_library, compute_version_diff, sha256_file, utc_now_iso
from integrity import check_roots, safe_output, write_sha256sums

OTHER = {"skip", "extract_archive", "write_text", "bundle_archive", "render_preview"}
OPS = COPY | LINK | OTHER


def private_hashes(docs):
    return {d["sha256"] for d in docs.values() if d["signals"]["disclosure_prohibited"] and d["sha256"]}


def restricted(docs, records):
    return private_hashes(docs) | {r.get("src_sha256") for r in records if r.get("op") == "quarantine"}


def check_destination(doc, dst):
    for blocked in doc["signals"].get("forbidden_destinations", []):
        root = blocked.rstrip("/").casefold()
        require(isinstance(dst,str) and dst.casefold() != root and not dst.casefold().startswith(root + "/"),
                "Workorder prohibits this target")


def file_mode(doc, op):
    if doc["signals"]["disclosure_prohibited"] or op == "quarantine":
        return 0o600 if doc["permissions"]["stat_mode"] & 0o200 else 0o400
    return doc["permissions"]["stat_mode"] & 0o666


def place(src, out, dst, digest, mode, on_collision, doc):
    """Hash before publication, avoid clobbering, and never widen existing permissions."""
    path = base = file_path(out, dst)
    count = 1
    while path.exists():
        if sha256_file(path) == digest and stat.S_IMODE(path.stat().st_mode) == mode:
            return path
        require(on_collision == "disambiguate", f"Destination already occupied: {dst}")
        suffix = "__" + digest[:8] + ("_" + str(count) if count > 1 else "")
        candidate = base.with_name(base.stem + suffix + base.suffix)
        check_destination(doc, candidate.relative_to(out).as_posix())
        path = file_path(out, candidate.relative_to(out).as_posix())
        count += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as td:
        tmp = Path(td) / "payload"
        with src.open("rb") as f, tmp.open("xb") as sink:
            shutil.copyfileobj(f, sink, 1024 * 1024)
        require(sha256_file(tmp) == digest, "Input changed during copy")
        tmp.chmod(mode)
        os.link(tmp, path)
    return path


def destination_dir(out, dst):
    folder = safe_output(out, dst)
    require(not folder.is_file() and Path(dst).parts[0].casefold() not in {x.casefold() for x in RESERVED},
            f"Invalid output directory: {dst}")
    return folder


def nonempty(s):
    return isinstance(s, str) and bool(s.strip())


def preflight(plan, docs, authority, out):
    """Validate all structures, namespaces, policy and dependencies before writing any payload."""
    operations = plan.get("operations", plan.get("ops"))
    require(isinstance(operations, list), "Expected operations array")
    curate(docs, plan.get("metadata_overrides", {}))
    lineage(docs, authority, plan.get("version_decisions", []))
    paths = {}
    for i, item in enumerate(operations):
        require(isinstance(item, dict) and item.get("op") in OPS, f"Unknown operation at index {i}")
        op, src, dst = item["op"], item.get("src"), item.get("dst")
        if op in COPY | LINK | {"extract_archive", "skip"}:
            require(src in docs, f"Unknown source at index {i}: {src}")
            if op != "skip":
                source(docs, src, archive=op in COPY)
                require(not docs[src]["signals"].get("copy_prohibited"), "Workorder prohibits placement")
                check_destination(docs[src], dst)
        if op in {"quarantine", "skip"}:
            require(nonempty(item.get("reason")) and nonempty(item.get("recovery")),
                    f"{src} needs reason and recovery")
        if op in COPY:
            require(item.get("on_collision", "disambiguate") in ("disambiguate", "error"), "No overwrite mode")
        if op == "write_text":
            require(nonempty(item.get("content")), "Expected nonempty text")
        if op == "render_preview":
            file_path(out, item["file"])
            destination_dir(out, item.get("out_dir", "previews"))
            continue
        if op == "skip":
            continue
        if op == "bundle_archive":
            destination_dir(out, item["src_dir"])
            file_path(out, dst + ".sha256")
        if op == "extract_archive":
            destination_dir(out, dst)
        else:
            file_path(out, dst)
        require(dst not in paths or (paths[dst] in COPY and op in COPY), f"Conflicting destination: {dst}")
        paths[dst] = op
        if op in LINK:
            canon = item["canonical"]
            require(nonempty(canon), "Missing canonical path")
            if canon.startswith("input:"):
                source(docs, canon[6:])
            else:
                file_path(out, canon)
                require(canon != dst, "Cannot alias itself")
            if op == "redirect":
                evidence(docs, item["evidence"])
                require(nonempty(item.get("reason")), "Redirect requires reason")
    for dst in paths:
        require(all(parent.as_posix() not in paths for parent in Path(dst).parents),
                f"Overlapping planned paths: {dst}")
    # Dependencies may appear in any order in a model-authored plan.
    return sorted(operations, key=lambda r: 1 if r["op"] in LINK else
                  2 if r["op"] == "render_preview" else 3 if r["op"] == "bundle_archive" else 0)


def pointer(docs, item, target_src, target, namespace, authority):
    op, src = item["op"], item["src"]
    original, canonical = source(docs, src), source(docs, target_src)
    identical = original["sha256"] == canonical["sha256"]
    require(identical == (op == "alias"), "Use alias only for identical bytes and redirect only for different versions")
    require(namespace in ("input", "output"), "Invalid alias namespace")
    if namespace == "input":
        require(target == target_src and target != src, "Invalid input alias target")
    if identical:
        named = authority.get(src, {}).get("canonical_path")
        require(not named or named == target_src, f"Alias conflicts with authority naming {named}")
    else:
        require(nonempty(item.get("reason")) and direction(
            docs, authority, item["evidence"], src, target_src, redirect=True),
            "Redirect requires an independent positive instruction in the requested direction")
    return dict(type="research_library_alias_pointer",
                alias_kind="exact_byte_duplicate" if identical else "administrative_redirect",
                original_src=src, original_sha256=original["sha256"], canonical_src=target_src,
                canonical_namespace=namespace, canonical_target=target, canonical_sha256=canonical["sha256"],
                exact_byte_match=identical, reason=item.get("reason", ""), evidence=item.get("evidence"))


def link(out, docs, item, records, authority):
    ref = item["canonical"]
    if ref.startswith("input:"):
        return pointer(docs, item, ref[6:], ref[6:], "input", authority)
    choices = [r for r in records if r.get("status") == "ok" and r["op"] in COPY - {"quarantine"}
               and ref in {r["dst"], r.get("requested_dst")}]
    if item["op"] == "alias":
        choices = [r for r in choices if r["src_sha256"] == docs[item["src"]]["sha256"]]
    require(choices and len({x["dst"] for x in choices}) == 1,
            f"Missing, ambiguous or mismatched output copy for canonical {ref}")
    copy = choices[0]
    p = pointer(docs, item, copy["src"], copy["dst"], "output", authority)
    require(sha256_file(file_path(out, copy["dst"])) == p["canonical_sha256"], "Canonical copy changed")
    return p


def execute(inp, out, docs, item, records, authority):
    op, src, dst = item["op"], item.get("src"), item.get("dst")
    rec = dict(op=op, status="ok")
    if dst:
        rec["dst"] = dst
    if item.get("reason"):
        rec["reason"] = item["reason"]
    if op in COPY | LINK | {"skip", "extract_archive"}:
        doc = docs[src]
        h = doc["sha256"]
        rec.update(src=src, src_sha256=h)
        if doc["signals"]["disclosure_prohibited"]:
            rec["reason"] = "Protected input. Content omitted."
    if op in {"skip", "quarantine"}:
        rec["recovery_action"] = item["recovery"]
    if op == "skip":
        rec.update(status="skipped_with_reason", dst=None)
    elif op in COPY:
        mode = file_mode(doc, op)
        path = place(inp / src, out, dst, h, mode, item.get("on_collision", "disambiguate"), doc)
        rec.update(dst=path.relative_to(out).as_posix(), requested_dst=dst, mode_octal=f"{mode:04o}",
                   dst_sha256=sha256_file(path), sha256_verified=True, size_bytes=path.stat().st_size)
        require(rec["dst_sha256"] == h, "Published copy changed")
        rec["collision_disambiguated"] = dst != rec["dst"]
    elif op in LINK:
        data = link(out, docs, item, records, authority)
        path = file_path(out, dst)
        save(path, data)
        rec.update(data, dst_sha256=sha256_file(path), requested_canonical=item["canonical"])
    elif op == "write_text":
        path = file_path(out, dst)
        require(hashlib.sha256(item["content"].encode()).hexdigest() not in private_hashes(docs),
                "Cannot export a protected document")
        save(path, item["content"])
        rec.update(dst_sha256=sha256_file(path))
    elif op == "extract_archive":
        rows = archives.members(inp / src, dst, private_hashes(docs))
        archives.extract(inp / src, out, dst, rows)
        rec.update(extracted_files=rows, extracted_count=len(rows))
    elif op == "bundle_archive":
        rec.update(archives.bundle(out, item["src_dir"], dst, restricted(docs, records)))
    elif op == "render_preview":
        from preview import render
        require(sha256_file(file_path(out, item["file"])) not in restricted(docs, records), "Restricted preview")
        rec.update(render(out, item["file"], item.get("out_dir", "previews")))
    return rec


def apply(audit, inp, out, plan):
    docs = {d["rel_path"]: d for d in audit["documents"]}
    queue = preflight(plan, docs, audit["version_authority"], out)
    log = out / "operations_log.json"
    records = load(log) if log.exists() else []
    require(isinstance(records, list) and all(isinstance(r, dict) and nonempty(r.get("op")) for r in records),
            "Malformed operations log. Preserve the original and restore a clean log.")
    stored = out / "library_manifest.json"
    previous = load(stored) if stored.exists() else {}
    require(not previous or previous.get("control_sha256") == audit["manifest_6dim"].get("control_sha256"),
            "Control files changed. Preserve this run and use a fresh output.")
    dims = previous.get("dimensions", {})
    overrides = plan.get("metadata_overrides", dims.get("2_metadata_fields", {}).get("curated_metadata", {}))
    decisions = plan.get("version_decisions", dims.get("5_version_diffs", {}).get("adjudicated_version_lineage", []))
    write_sha256sums([(doc["sha256"], p) for p, doc in docs.items() if doc["sha256"]], out / "INPUT_SHA256SUMS.txt")
    results = []
    for item in queue:
        try:
            entry = execute(inp, out, docs, item, records, audit["version_authority"])
        except Exception as exc:
            entry = dict(op=item["op"], src=item.get("src"), dst=item.get("dst"), status="failed",
                         reason=str(exc)[:280], recovery_action="Inspect policy, paths, free space and source integrity. Retry only this operation.")
        results.append(entry)
        records.append(dict(entry, timestamp=utc_now_iso()))
        save(log, records, generated=True)
    manifest, csv, searches = projections(audit, records, overrides, decisions)
    save(out / "metadata_catalog.csv", csv, generated=True)
    save(out / "search_results.json", searches, generated=True)
    if searches:
        save(log, records + [dict(op="search", status="ok", timestamp=utc_now_iso(),
                                  query_sha256=r["query_sha256"], id=r["id"], matched=r["matched"]) for r in searches],
             generated=True)
        manifest["applied_operations_summary"]["search"] = manifest["applied_operations_summary"].get("search", 0) + len(searches)
    save(out / "library_manifest.json", manifest, generated=True)
    failures = [r for r in results if r["status"] not in {"ok", "skipped_with_reason"}]
    print(json.dumps(dict(succeeded=len(results)-len(failures), failures=failures,
                          destinations=[r.get("dst") for r in results if r.get("dst") and r["status"] == "ok"],
                          searches=len(searches)), ensure_ascii=False))
    return bool(failures)


def search_handover(audit, out, query, limit):
    """Use only verified placements and pointer routes. Leave the delivery untouched."""
    docs = {d["rel_path"]: d for d in audit["documents"]}
    records = load(out / "operations_log.json")
    require(isinstance(records, list), "Invalid operation log")
    for r in records:
        if r.get("status") != "ok" or r["op"] not in COPY | LINK:
            continue
        item = source(docs, r["src"], archive=r["op"] in COPY)
        require(item["sha256"] == r["src_sha256"], f"Stale source: {r['src']}")
        target = file_path(out, r["dst"])
        require(r["dst_sha256"] == sha256_file(target), f"Stale target: {r['dst']}")
        if r["op"] in COPY:
            require(r["dst_sha256"] == r["src_sha256"], "Unverified placement")
        else:
            actual = link(out, docs, dict(r, canonical=r["requested_canonical"]), records, audit["version_authority"])
            require(load(target) == actual and all(r[k] == v for k, v in actual.items()), "Stale pointer")
    versions = load(out / "library_manifest.json")["dimensions"]["5_version_diffs"]
    decisions = lineage(docs, audit["version_authority"], versions["adjudicated_version_lineage"])
    return search(audit, query, records, limit=limit, decisions=decisions)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for action in sorted(OPS | {"diff", "apply_plan", "search", "read"}):
        p = sub.add_parser(action.replace("_", "-"))
        p.add_argument("--input", required=True, type=Path)
        p.add_argument("--work", type=Path)
        if action in {"diff", "search", "read"}:
            if action == "diff":
                p.add_argument("--a", required=True)
                p.add_argument("--b", required=True)
            elif action == "search":
                p.add_argument("--output", type=Path, help="Also route through verified output copies and aliases")
                p.add_argument("--query", required=True)
                p.add_argument("--top-k", type=int, default=8)
            else:
                p.add_argument("--src", required=True)
                p.add_argument("--locator", required=True)
                p.add_argument("--offset", type=int, default=0)
                p.add_argument("--limit", type=int, default=2000)
            continue
        p.add_argument("--output", required=True, type=Path)
        if action == "apply_plan":
            p.add_argument("--plan", type=Path, required=True)
            continue
        p.add_argument("--reason", required=action in {"quarantine", "skip", "redirect"})
        if action in COPY | LINK | {"skip", "extract_archive"}:
            p.add_argument("--src", required=True)
        if action not in {"render_preview", "skip"}:
            p.add_argument("--dst", required=True)
        if action in {"skip", "quarantine"}:
            p.add_argument("--recovery", required=True)
        if action in LINK:
            p.add_argument("--canonical", required=True)
        if action == "redirect":
            p.add_argument("--evidence", required=True)
        if action == "bundle_archive":
            p.add_argument("--src-dir", required=True)
        if action == "write_text":
            p.add_argument("--content", required=True)
        if action == "render_preview":
            p.add_argument("--file", required=True)
            p.add_argument("--out-dir", default="previews")
        if action in COPY:
            p.add_argument("--on-collision", choices=["disambiguate", "error"], default="disambiguate")
    args = ap.parse_args()
    inp, out, work = args.input, getattr(args, "output", None), args.work
    check_roots(inp, out, work)
    audit = audit_input_library(inp, work_dir=work)
    docs = {d["rel_path"]: d for d in audit["documents"]}
    if args.cmd == "diff":
        result = compute_version_diff(source(docs, args.a), source(docs, args.b))
    elif args.cmd == "search":
        result = (search_handover(audit, out, args.query, args.top_k) if out else
                  search(audit, args.query, limit=args.top_k))
    elif args.cmd == "read":
        _, text = evidence(docs, f"{args.src}[{args.locator}]")
        require(args.offset >= 0 and args.limit > 0, "Invalid read bounds")
        result = dict(length=len(text), offset=args.offset, text=text[args.offset:args.offset + args.limit])
    else:
        if args.cmd == "apply-plan":
            require(args.plan.is_file() and not args.plan.is_symlink(), "Expected a regular plan file")
            plan = load(args.plan)
        else:
            item = {k: v for k, v in vars(args).items() if k not in {"input", "work", "output", "cmd"} and v is not None}
            plan = {"operations": [dict(item, op=args.cmd.replace("-", "_"))]}
        out.mkdir(parents=True, exist_ok=True)
        return int(apply(audit, inp, out, plan))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        raise SystemExit("Plan not applied completely: " + str(exc))
