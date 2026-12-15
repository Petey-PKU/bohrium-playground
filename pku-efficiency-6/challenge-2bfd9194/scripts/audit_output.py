#!/usr/bin/env python3
"""Reconcile the native delivery with source bytes, workorder and actual output."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
import stat

import archives
from catalog import COPY, LINK, file_path, load, projections, require, save, source
from doc_extract import audit_input_library, sha256_file, utc_now_iso, validate_output_contract
from integrity import check_roots, finalize, verify_inputs
from lib_ops import check_destination, OPS, file_mode, nonempty, pointer, private_hashes, restricted
from preview import check_previews
from mapping import reuse

DATA_ERRORS = (OSError, KeyError, ValueError, TypeError, AttributeError, IndexError, RecursionError)


def verify_entry(inp, out, docs, r, records, authority):
    op, src, dst = r["op"], r.get("src"), r.get("dst")
    status = r["status"]
    if op == "reuse":
        expected = reuse(docs,r,records,out)
        require(all(r.get(k)==v for k,v in expected.items()), "Invalid reused duplicate")
        return
    if op == "skip":
        require(src in docs and status == "skipped_with_reason" and nonempty(r.get("reason"))
                and nonempty(r.get("recovery_action")), "Skip needs source, reason and recovery")
        return
    require(status == "ok" and op in OPS | {"search"}, "Invalid operation or status")
    if op in COPY | LINK | {"write_text"}:
        path = file_path(out, dst)
        require(r["dst_sha256"] == sha256_file(path), f"Output digest mismatch: {dst}")
    if op in COPY | LINK | {"extract_archive"}:
        doc = source(docs, src, archive=op in COPY)
        require(not doc["signals"].get("copy_prohibited"), "Workorder prohibits placement")
        check_destination(doc,dst)
        require(doc["sha256"] == r["src_sha256"], f"Source digest mismatch: {src}")
    if op in COPY:
        mode = stat.S_IMODE(path.stat().st_mode)
        require(mode == file_mode(doc, op) and r["mode_octal"] == f"{mode:04o}", f"Access mode mismatch: {dst}")
        require(r["dst_sha256"] == doc["sha256"] and r["size_bytes"] == path.stat().st_size
                and r["sha256_verified"] is True, f"Unverified copy: {dst}")
        if op == "quarantine":
            require(nonempty(r["reason"]) and nonempty(r["recovery_action"]), f"Incomplete quarantine: {src}")
    elif op in LINK:
        ns, target = r["canonical_namespace"], r["canonical_target"]
        expected = pointer(docs, r, r["canonical_src"], target, ns, authority)
        require(load(path) == expected and all(r[k] == v for k, v in expected.items()), f"Pointer mismatch: {dst}")
        if ns == "output":
            require(dst != target and sha256_file(file_path(out, target)) == expected["canonical_sha256"]
                    and any(x.get("op") in COPY - {"quarantine"} and x.get("status") == "ok"
                            and x["dst"] == target and x["src"] == r["canonical_src"] for x in records),
                    f"Missing canonical copy: {target}")
    elif op == "extract_archive":
        rows = archives.members(inp / src, dst, private_hashes(docs))
        require(rows == r["extracted_files"] and len(rows) == r["extracted_count"], "Member inventory mismatch")
        archives.verify_extraction(out, dst, rows)
    elif op == "bundle_archive":
        archives.check_bundle(out, r["src_dir"], dst, restricted(docs, records), r)
    elif op == "write_text":
        require(r["dst_sha256"] not in private_hashes(docs), f"Unauthorized text export: {dst}")


def satisfies(req, r):
    op = req["op"]
    if op != r["op"] and not (op in {"copy", "ingest"} and r["op"] in {"copy", "ingest", "restore"}):
        return False
    if "src" in req and req["src"] != r.get("src", r.get("src_dir", r.get("source_file"))):
        return False
    if "dst" in req and req["dst"].rstrip("/") != r.get("dst", r.get("pdf_preview")):
        return False
    if "canonical" in req:
        key = req["canonical"]
        if key.startswith("input:"):
            return r.get("canonical_namespace") == "input" and r.get("canonical_target") == key[6:]
        return r.get("canonical_namespace") == "output" and key in (r.get("canonical_src"), r.get("canonical_target"))
    return True


def native_records(obj, docs, verified, errors):
    """Check concrete source/destination assertions without imposing a native result schema."""
    if isinstance(obj, list):
        for item in obj:
            native_records(item, docs, verified, errors)
    elif isinstance(obj, dict):
        src = obj.get("src", obj.get("source_path"))
        dst = obj.get("dst", obj.get("dest", obj.get("alias_pointer_dst")))
        if isinstance(src, str) and isinstance(dst, str) and obj.get("status") not in ("skipped", "failed", "blocked", "partial"):
            src = src.removeprefix("/input/")
            dst = dst.removeprefix("/app/output/")
            matches = [r for r in verified if r.get("src") == src and r.get("dst") == dst]
            if not matches:
                errors.append(f"Native source/destination lacks verified action: {src} -> {dst}")
            elif not any(all(obj[k] == r.get(k) for k in ("src_sha256", "dst_sha256", "canonical_sha256",
                                                           "canonical_namespace", "exact_byte_match") if k in obj and k in r)
                         and ("sha256" not in obj or obj["sha256"] in (r.get("src_sha256"), r.get("dst_sha256")))
                         for r in matches):
                errors.append(f"Native digest or pointer fields conflict with operation: {src}")
            elif obj.get("canonical_target") and not any(
                    r.get("canonical_target") == obj["canonical_target"] for r in matches):
                errors.append(f"Native alias target mismatch: {src}")
        for value in obj.values():
            native_records(value, docs, verified, errors)


def reconcile(audit, inp, out, result, records, errors, warnings, pending=None):
    docs = {d["rel_path"]: d for d in audit["documents"]}
    verified, failures = [], []
    for idx, r in enumerate(records):
        try:
            if r["op"] == "blocked":
                require(r.get("status") == "blocked" and r.get("reason") and r.get("recovery_action"),
                        "Blocked operation needs reason and recovery")
                continue
            if r["op"] in {"audit_scan", "exception_detected"}:
                continue
            if r.get("status") in {"unavailable", "failed"}:
                failures.append(r)
                continue
            verify_entry(inp, out, docs, r, records, audit["version_authority"])
            verified.append(r)
        except Exception as exc:
            errors.append(f"operations_log.json[{idx}] invalid: {str(exc)[:200]}")
    for failure in failures:
        if not any(all(failure.get(k) == r.get(k) for k in ("op", "src", "dst", "source_file"))
                   for r in verified):
            errors.append(f"Unresolved failed operation: {failure.get('op')} {failure.get('src')} -> {failure.get('dst')}")
    disposition = COPY | {"skip", "alias", "extract_archive", "reuse"}
    accounted = {r["src"] for r in verified if r["op"] in disposition}
    missing = sorted(set(docs) - accounted)
    if missing:
        errors.append(f"Missing dispositions: {missing}")
    if any(d["sha256"] and not d["signals"]["disclosure_prohibited"] for d in docs.values()) and not any(
            r["op"] in COPY | {"extract_archive"} for r in verified):
        if result.get("status") in ("completed", "complete", "success", "ok"):
            errors.append("No actual placement for readable materials")
        else:
            warnings.append("No physical library created. Review all skipped sources.")
    work = audit["workorder"]
    requested = []
    for req in work["required_operations"]:
        if req["op"] not in OPS | {"search"}:
            warnings.append(f"Verify unrecognized operation manually: {req['op']}")
            continue
        ok = any(satisfies(req, r) for r in verified)
        requested.append(dict(request=req, verified=ok))
        if not ok:
            (warnings if pending else errors).append("Missing required operation " + json.dumps(req, ensure_ascii=False))
            if result.get("status") in ("completed", "complete", "success", "ok"):
                errors.append("Completion claim contradicted by unmet workorder")
    preserved = {r["src"] for r in verified if r["op"] in COPY}
    for r in verified:
        if r["op"] == "redirect" and r["src"] not in preserved:
            errors.append("A non-identical redirect cannot replace preservation: " + r["src"])
    native_records(result, docs, verified, errors)
    forbidden = private_hashes(docs)
    private_targets = {r["dst"] for r in verified if r["op"] in COPY and r["src_sha256"] in forbidden}
    for path in out.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(out).as_posix()
        if rel.endswith(".alias.json") and not any(r["op"] in LINK | COPY and r["dst"] == rel for r in verified):
            errors.append(f"Unverified alias file: {rel}")
        if forbidden and rel not in private_targets and sha256_file(path) in forbidden:
            errors.append(f"Protected copy without authorization: {rel}")
    errors.extend(check_previews(out, verified))
    manifest = load(out / "library_manifest.json")
    dims = manifest["dimensions"]
    m, csv, searches = projections(audit, records, dims["2_metadata_fields"]["curated_metadata"],
                                   dims["5_version_diffs"]["adjudicated_version_lineage"])
    require(m["dimensions"] == dims and m["applied_operations_summary"] == manifest["applied_operations_summary"],
            "Manifest dimension or action summary mismatch")
    require((out / "metadata_catalog.csv").read_bytes() == csv.encode(), "Metadata catalog diverges from source evidence")
    require(load(out / "search_results.json") == searches, "Search records differ from fresh retrieval")
    for item in searches:
        require(any(r["op"] == "search" and all(r.get(k) == item[k] for k in ("id", "query_sha256", "matched"))
                    for r in verified), f"Missing search log for {item['id']}")
    return dict(total_files=len(docs), accounted=len(accounted), missing=missing, requested=requested,
                successful_records=dict(Counter(r["op"] for r in verified)), checked_searches=len(searches))


def final_tree(out):
    # List names, including finalization artifacts. Sizes of self-referential files cannot be stable.
    paths = {p.relative_to(out).as_posix() + ("/" if p.is_dir() else "") for p in out.rglob("*")}
    paths.update(["directory_tree.txt", "audit_report.json", "replay_verify.py", "SHA256SUMS.txt"])
    save(out / "directory_tree.txt", "".join(json.dumps(p, ensure_ascii=False) + "\n" for p in sorted(paths)), generated=True)


def run_audit(input_dir, output_dir, work_dir=None, *, pending=None, inventory=None):
    check_roots(input_dir, output_dir, work_dir)
    audit = inventory if inventory is not None else audit_input_library(input_dir, work_dir=work_dir)
    work = audit["workorder"]
    errors, warnings = verify_inputs(audit, output_dir), []
    result, checks = {}, {}
    try:
        result = load(output_dir / "result.json")
        contract = validate_output_contract(result, work)
        errors.extend(contract["errors"])
        warnings.extend(contract["warnings"])
        checks["native_contract"] = contract
    except DATA_ERRORS as exc:
        errors.append("Missing or invalid result.json: " + type(exc).__name__)
    try:
        ops = load(output_dir / "operations_log.json")
        require(isinstance(ops, list) and all(isinstance(r, dict) for r in ops), "Expected array of operation objects")
        checks["handover"] = reconcile(audit, input_dir, output_dir, result, ops, errors, warnings, pending)
    except DATA_ERRORS as exc:
        errors.append("Cannot reconcile delivery: " + str(exc)[:250])
    report = dict(case_id=work["case_id"], audited_at=utc_now_iso(), checks=checks, overall_pass=not errors,
                  hard_error_count=len(errors), hard_errors=errors, warning_count=len(warnings), warnings=warnings,
                  scope="Structural, source and artifact checks. Review prose instructions and scientific interpretation manually.")
    if pending is not None:
        report["task_complete"] = not pending and not errors
        report["pending"] = pending
    final_tree(output_dir)
    finalize(output_dir, "audit_report.json", report)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    try:
        report = run_audit(args.input, args.output, args.work)
    except DATA_ERRORS as exc:
        print(f"Audit could not run: {exc}")
        return 2
    print("PASS" if report["overall_pass"] else "NEEDS_FIX",
          report["hard_error_count"], "errors,", report["warning_count"], "warnings")
    for msg in (report["hard_errors"] + report["warnings"])[:20]:
        print(msg)
    return 0 if report["overall_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
