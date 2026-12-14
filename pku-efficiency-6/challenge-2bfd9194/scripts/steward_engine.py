#!/usr/bin/env python3
"""Stage-1 read-only audit, identity analysis & safe early checkpoint engine for challenge-2bfd9194 v3.0.

Key v3.0 capabilities:
- Read-only /input inventory (4-tuple permissions, symlink confinement, recoverable PDF %%EOF,
  SHA-256 cached extraction, budgeted OCR) with strict disclosure isolation.
- Evidence-backed document identity & partial-order administrative DAG (moderate text similarity
  surfaced as candidates instead of over-merging independent reports).
- Immediate safe early checkpoint materialization of unambiguous readable authorized files into
  `/app/output/library/` + initial `manifest.json` & `SHA256SUMS.txt` + partial `result.json`,
  protecting deliverables even if execution is interrupted before Stage 2.
- Compact `review_digest.md` with native `output_contract`, `requested_operations`, and `--query`/`--read-doc`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import stat
import sys
from typing import Any, Dict, List, Optional, Set

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib_common import (  # noqa: E402
    OCRBudget,
    append_jsonl,
    detect_available_tools,
    extract_document_content,
    safe_extract_archive,
    sha256_file,
    sniff_file_type,
    utc_now_iso,
    write_json_atomic,
    write_text_atomic,
)
from library_identity import (  # noqa: E402
    build_library_identity,
    extract_companion_metadata,
    extract_provenance_metadata,
)
from workorder import (  # noqa: E402
    execute_library_searches,
    load_directory_template,
    load_metadata_mapping,
    parse_workorder,
)

CONTROL_FILENAMES = {"case.json", "task.md"}
CONTROL_DIRS = {"environment", "__pycache__", ".git"}


def _is_within(child: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def inventory_input_tree(
    input_dir: pathlib.Path,
    work_dir: pathlib.Path,
    op_log: pathlib.Path,
    expand_archives: bool = True,
    declared_permissions_policy: Optional[str] = None,
) -> Dict[str, Any]:
    """Read-only inventory with symlink confinement and 4-tuple permission auditing."""
    records: List[Dict[str, Any]] = []
    exceptions: List[Dict[str, Any]] = []
    empty_dirs: List[str] = []
    control_files: List[str] = []
    visited_real_dirs: Set[str] = set()
    file_counter = 0
    input_root_resolved = input_dir.resolve()

    def add_exception(
        code: str,
        rel_path: str,
        reason: str,
        severity: str = "warning",
        recovery: str = "",
        file_id: Optional[str] = None,
    ) -> None:
        rec = {
            "error_code": code,
            "file_id": file_id,
            "path": rel_path,
            "severity": severity,
            "reason": reason,
            "recovery_action": recovery,
            "recorded_at": utc_now_iso(),
        }
        exceptions.append(rec)
        append_jsonl(op_log, {"event": "exception", **rec})

    def scan_directory(current: pathlib.Path, rel_prefix: str = "", origin_archive: Optional[str] = None, scope_root: pathlib.Path = input_root_resolved) -> None:
        nonlocal file_counter
        try:
            real = str(current.resolve())
        except Exception:
            real = str(current)
        if real in visited_real_dirs:
            add_exception("ERR_CYCLIC_SYMLINK", rel_prefix or ".", f"Directory cycle pointing to {real}", "error", "Remove cyclic symlink.")
            return
        visited_real_dirs.add(real)

        # Check POSIX mode even if running as root!
        try:
            dst = os.lstat(current)
            dmode = stat.S_IMODE(dst.st_mode)
            if rel_prefix and (dmode & 0o555) == 0:
                add_exception("ERR_PERMISSION_DENIED", rel_prefix, f"Directory has restricted POSIX mode {oct(dmode)} (no read/exec bits).", "error", f"Grant read+execute permission (chmod u+rx) on '{rel_prefix}'.")
                return
        except OSError:
            pass

        try:
            entries = sorted(os.listdir(current))
        except PermissionError as exc:
            add_exception("ERR_PERMISSION_DENIED", rel_prefix or ".", f"Cannot list directory: {exc}", "error", f"Grant read+execute permission (chmod u+rx) on '{rel_prefix or '.'}'.")
            return
        except OSError as exc:
            add_exception("ERR_IO_READ", rel_prefix or ".", f"Cannot read directory: {exc}", "error", "Inspect filesystem permissions.")
            return

        if not entries and rel_prefix:
            empty_dirs.append(rel_prefix)
            add_exception("ERR_EMPTY_DIR", rel_prefix, "Directory contains no files or subdirectories.", "info", "Confirm whether empty directory was intentional.")
            return

        for name in entries:
            if name in (".DS_Store", "Thumbs.db"):
                continue
            full = current / name
            rel = f"{rel_prefix}/{name}" if rel_prefix else name

            if not rel_prefix and origin_archive is None:
                if name in CONTROL_FILENAMES:
                    control_files.append(rel)
                    continue
                if name in CONTROL_DIRS and full.is_dir():
                    control_files.append(rel + "/")
                    continue

            try:
                lst = os.lstat(full)
            except OSError as exc:
                add_exception("ERR_LSTAT_FAILED", rel, str(exc), "error", "Verify filesystem mount/permissions.")
                continue

            mode_int = stat.S_IMODE(lst.st_mode)
            mode_oct = oct(mode_int)
            is_symlink = stat.S_ISLNK(lst.st_mode)
            symlink_target = os.readlink(full) if is_symlink else None

            if is_symlink:
                if not full.exists():
                    file_counter += 1
                    fid = f"F{file_counter:04d}"
                    records.append({
                        "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                        "origin_archive": origin_archive, "is_symlink": True, "symlink_target": symlink_target,
                        "permissions_octal": mode_oct, "posix_mode": mode_oct,
                        "declared_access_policy": declared_permissions_policy,
                        "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False,
                        "readable": False, "size_bytes": 0,
                        "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                        "sha256": None,
                        "sniff": {"extension": full.suffix.lower(), "detected_kind": "broken_symlink", "detected_mime": "inode/symlink", "is_corrupt": True, "corrupt_reason": "broken_symlink", "extension_mismatch": False, "is_empty": False},
                        "disposition_hint": "skipped_broken_symlink",
                    })
                    add_exception("ERR_BROKEN_SYMLINK", rel, f"Symlink target does not exist: {symlink_target}", "error", f"Restore missing target '{symlink_target}'.", fid)
                    continue
                # Confine valid symlinks to authorized scope_root!
                if not _is_within(full, scope_root):
                    file_counter += 1
                    fid = f"F{file_counter:04d}"
                    records.append({
                        "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                        "origin_archive": origin_archive, "is_symlink": True, "symlink_target": symlink_target,
                        "permissions_octal": mode_oct, "posix_mode": mode_oct,
                        "declared_access_policy": declared_permissions_policy,
                        "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False,
                        "readable": False, "size_bytes": 0,
                        "mtime_iso": dt.datetime.fromtimestamp(lst.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                        "sha256": None,
                        "sniff": {"extension": full.suffix.lower(), "detected_kind": "out_of_scope_symlink", "detected_mime": "inode/symlink", "is_corrupt": False, "corrupt_reason": None, "extension_mismatch": False, "is_empty": False},
                        "disposition_hint": "skipped_symlink_outside_scope",
                    })
                    add_exception("ERR_SYMLINK_OUTSIDE_SCOPE", rel, f"Symlink target '{symlink_target}' resolves outside authorized input root; not followed.", "error", "Copy authorized file inside /input instead of linking externally.", fid)
                    continue
                if full.is_dir():
                    scan_directory(full, rel, origin_archive=origin_archive, scope_root=scope_root)
                    continue

            if stat.S_ISDIR(lst.st_mode):
                scan_directory(full, rel, origin_archive=origin_archive, scope_root=scope_root)
                continue

            if not stat.S_ISREG(lst.st_mode) and not (is_symlink and full.is_file()):
                add_exception("ERR_NON_REGULAR_FILE", rel, f"Special filesystem node (mode={mode_oct})", "warning", "Replace with regular file if archival is required.")
                continue

            file_counter += 1
            fid = f"F{file_counter:04d}"
            st = full.stat()
            eff_mode_int = stat.S_IMODE(st.st_mode)
            eff_mode_oct = oct(eff_mode_int)
            size_bytes = st.st_size
            mtime_iso = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).isoformat().replace("+00:00", "Z")

            # 4-tuple permission audit: detect chmod 000 even under root!
            no_read_bits = (eff_mode_int & 0o444) == 0
            restricted_name = bool(re.search(r"(restricted|confidential|private_only|no_disclosure|绝密|保密)", rel, re.IGNORECASE))
            if no_read_bits:
                records.append({
                    "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                    "origin_archive": origin_archive, "is_symlink": is_symlink, "symlink_target": symlink_target,
                    "permissions_octal": eff_mode_oct, "posix_mode": eff_mode_oct,
                    "declared_access_policy": declared_permissions_policy,
                    "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False,
                    "readable": False, "size_bytes": size_bytes, "mtime_iso": mtime_iso, "sha256": None,
                    "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "detected_mime": "application/octet-stream", "is_corrupt": False, "corrupt_reason": None, "extension_mismatch": False, "is_empty": False},
                    "disposition_hint": "skipped_unreadable",
                })
                add_exception("ERR_PERMISSION_DENIED", rel, f"File has POSIX mode {eff_mode_oct} with zero read bits (treated as unauthorized even under elevated privileges).", "error", f"Grant read permission (chmod u+r) on '{rel}' and re-run.", fid)
                continue

            digest, hash_err = sha256_file(full)
            if hash_err is not None:
                records.append({
                    "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                    "origin_archive": origin_archive, "is_symlink": is_symlink, "symlink_target": symlink_target,
                    "permissions_octal": eff_mode_oct, "posix_mode": eff_mode_oct,
                    "declared_access_policy": declared_permissions_policy,
                    "effective_readability": False, "authorized_for_processing": False, "authorized_for_disclosure": False,
                    "readable": False, "size_bytes": size_bytes, "mtime_iso": mtime_iso, "sha256": None,
                    "sniff": {"extension": full.suffix.lower(), "detected_kind": "unreadable", "detected_mime": "application/octet-stream", "is_corrupt": False, "corrupt_reason": None, "extension_mismatch": False, "is_empty": False},
                    "disposition_hint": "skipped_unreadable",
                })
                add_exception("ERR_PERMISSION_DENIED" if "PermissionError" in hash_err else "ERR_IO_READ", rel, hash_err, "error", f"Grant read permission on '{rel}'.", fid)
                continue

            sniff = sniff_file_type(full)
            auth_disclosure = not (restricted_name or eff_mode_int in (0o400, 0o600))
            rec = {
                "file_id": fid, "rel_path": rel, "abs_path": str(full), "filename": name,
                "origin_archive": origin_archive, "is_symlink": is_symlink, "symlink_target": symlink_target,
                "permissions_octal": eff_mode_oct, "posix_mode": eff_mode_oct,
                "declared_access_policy": declared_permissions_policy,
                "effective_readability": True, "authorized_for_processing": True, "authorized_for_disclosure": auth_disclosure,
                "disclosure_prohibited": restricted_name,
                "readable": True, "size_bytes": size_bytes, "mtime_iso": mtime_iso, "sha256": digest,
                "sniff": sniff, "disposition_hint": "normal",
            }
            records.append(rec)
            append_jsonl(op_log, {"event": "discovered", "file_id": fid, "rel_path": rel, "sha256": digest, "kind": sniff["detected_kind"], "size_bytes": size_bytes})

            if sniff.get("is_empty"):
                add_exception("ERR_EMPTY_FILE", rel, "Zero-byte empty file.", "warning", "Verify transfer integrity; quarantined.", fid)
            if sniff.get("extension_mismatch"):
                add_exception("ERR_EXTENSION_MISMATCH", rel, f"Extension '{sniff['extension']}' contradicts detected content kind '{sniff['detected_kind']}'.", "warning", "Do not trust filename extension blindly.", fid)
            if sniff.get("is_corrupt"):
                add_exception("ERR_CORRUPT_FILE", rel, f"Structural integrity failed: {sniff.get('corrupt_reason')}", "error", "Obtain uncorrupted source copy and verify SHA-256.", fid)

            if expand_archives and origin_archive is None and sniff["detected_kind"] in ("zip", "tar", "gzip") and not sniff.get("is_corrupt"):
                arch_dest = work_dir / "extracted_archives" / f"{fid}_{digest[:10]}"
                ext_res = safe_extract_archive(full, sniff["detected_kind"], arch_dest)
                for blk in ext_res.get("blocked_members", []):
                    add_exception("ERR_ARCHIVE_UNSAFE", f"{rel}::{blk['member']}", blk["reason"], "error", "Blocked unsafe archive member; inspect archive provenance.", fid)
                if ext_res.get("extracted_paths"):
                    append_jsonl(op_log, {"event": "archive_expanded", "file_id": fid, "rel_path": rel, "extracted_count": len(ext_res["extracted_paths"])})
                    scan_directory(arch_dest, rel_prefix=f"{rel}::extracted", origin_archive=rel, scope_root=arch_dest.resolve())

    scan_directory(input_dir)
    if not records:
        add_exception("ERR_EMPTY_INPUT_CORPUS", ".", "Input directory contains zero discoverable library files.", "error", "Verify input mount path and permissions.")

    return {"records": records, "exceptions": exceptions, "empty_dirs": empty_dirs, "control_files": control_files}


def _build_review_queue_and_digest(
    workorder: Dict[str, Any],
    records: List[Dict[str, Any]],
    extractions: Dict[str, Dict[str, Any]],
    metadata_map: Dict[str, Dict[str, Any]],
    identity: Dict[str, Any],
    exceptions: List[Dict[str, Any]],
    search_results: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], str]:
    """Generate compact, high-signal Document Info Cards + structured review_queue.json."""
    by_id = {r["file_id"]: r for r in records}
    queue: List[Dict[str, Any]] = []

    for doc in identity["documents"]:
        if doc["fork_conflict"]:
            queue.append({"queue_id": f"REV-{len(queue)+1:02d}", "kind": "fork_conflict", "document_id": doc["document_id"], "members": [m["rel_path"] for m in doc["members"]], "action": "Inspect conflicting versions and admin notes; resolve or explicitly retain conflict."})
        elif not doc["has_canonical"] and any(m["version_status"] == "obsolete_no_replacement" for m in doc["members"]):
            queue.append({"queue_id": f"REV-{len(queue)+1:02d}", "kind": "obsolete_singleton", "document_id": doc["document_id"], "members": [m["rel_path"] for m in doc["members"]], "action": "Confirm no replacement file exists; canonical_file_id remains null."})
    for amb in identity.get("ambiguities") or []:
        queue.append({"queue_id": f"REV-{len(queue)+1:02d}", "kind": "ambiguous_admin_reference", "detail": amb, "action": "Disambiguate basename reference using actual file contents."})
    for cf in workorder["output_contract_fields"]:
        queue.append({"queue_id": f"REV-{len(queue)+1:02d}", "kind": "verify_contract_field", "field": cf["name"], "expected_type": cf["expected_type"], "action": f"Ensure result.json['{cf['name']}'] holds genuine case-specific content (no placeholders)."})

    lines: List[str] = [
        f"# Research Library Review Dossier (v3.0) — `{workorder['case_id']}`",
        "",
        "## 1. Native Workorder & Output Contract (Read `/input/case.json` & `/input/task.md` Completely)",
        f"- `case_id`: `{workorder['case_id']}` | `additionalProperties`: `{workorder.get('additional_properties_allowed', True)}`",
        f"- `output_contract_fields`: `{json.dumps([c['name'] for c in workorder['output_contract_fields']], ensure_ascii=False)}`",
        f"- `required_output_files`: `{json.dumps(workorder['required_output_files'], ensure_ascii=False)}`",
        f"- `requested_operations`: **{len(workorder.get('requested_operations') or [])}** | `searches_and_questions`: **{len(workorder['searches_and_questions'])}**",
        f"- `directory_rules`: `{json.dumps(workorder['rules'].get('directory_rules'), ensure_ascii=False)}` | `naming_rules`: `{json.dumps(workorder['rules'].get('naming_rules'), ensure_ascii=False)}`",
    ]
    if workorder.get("output_contract_raw") is not None:
        raw_c = json.dumps(workorder["output_contract_raw"], ensure_ascii=False)
        lines.append(f"- `native_output_contract_raw`: `{raw_c[:1200]}`" + (" ..." if len(raw_c) > 1200 else ""))
    if workorder.get("requested_operations"):
        lines.append("\n### Requested Recovery / Restoration Operations (Auto-Queued for Stage 2 Execution)")
        for op in workorder["requested_operations"]:
            lines.append(f"- `{op['operation_id']}` `{op['action']}` `{op['source']}` -> `{op['destination']}` ({op['source_locator']})")
    lines.append("\n## 2. Administrative Version Notes & Companion Metadata Tables")
    admin_recs = [r for r in records if r["readable"] and r.get("authorized_for_disclosure", True) and metadata_map[r["file_id"]]["fields"]["doc_type"]["value"] in ("admin_notes_and_manifests", "metadata_and_tables")]
    if not admin_recs:
        lines.append("- None auto-classified; inspect document cards below.")
    else:
        for ar in admin_recs:
            raw_admin = (extractions[ar["file_id"]].get("text") or "").strip()
            lines.append(f"### `{ar['rel_path']}` (`{ar['file_id']}`, `{ar['sniff']['detected_kind']}`, len={len(raw_admin)} chars)")
            lines.append("```text")
            if len(raw_admin) > 6000:
                lines.append(raw_admin[:6000])
                lines.append(f"\n[TRUNCATED at 6000/{len(raw_admin)} chars — inspect remaining with: --read-doc {ar['file_id']} --offset 6000]")
            else:
                lines.append(raw_admin)
            lines.append("```")

    lines.append("\n## 3. Logical Document Identity Cards (All Documents)")
    for doc in identity["documents"]:
        can_lbl = f"`{doc['canonical_path']}` (`{doc['canonical_file_id']}`)" if doc["canonical_file_id"] else "`null` (NO CANONICAL)"
        lines.append(f"\n### {doc['document_id']} — Canonical: {can_lbl} | ForkConflict={doc['fork_conflict']} | Files={doc['member_count']}")
        if doc["aliases"]:
            al_str = ", ".join(f"{a['alias_value']} ({a['alias_kind']})" for a in doc["aliases"][:8])
            lines.append(f"- **Aliases**: {al_str}")
        for m in doc["members"]:
            fid = m["file_id"]
            r = by_id[fid]
            mf = metadata_map[fid]["fields"]
            ext = extractions[fid]
            allow_disc = bool(r.get("authorized_for_disclosure", True))
            head_snip = re.sub(r"\s+", " ", (ext.get("text") or "")[:360]).strip() if allow_disc else "[REDACTED: authorized_for_disclosure=false]"
            lines.append(
                f"- `{fid}` `{r['rel_path']}` | `{m['version_status']}` (superseded_by=`{m['superseded_by']}`) | "
                f"kind=`{r['sniff']['detected_kind']}` | perm=`{r['posix_mode']}` | sha=`{m['sha256_prefix']}` | "
                f"title=`{mf['title']['value']}` | year=`{mf['year']['value']}` | ver=`{mf['internal_version']['value']}` | doi=`{mf['doi']['value']}`"
            )
            if head_snip:
                lines.append(f"  - snippet: `{head_snip}`")
            if metadata_map[fid]["conflicts"]:
                lines.append(f"  - metadata_conflicts: `{json.dumps(metadata_map[fid]['conflicts'], ensure_ascii=False)}`")
        for e in doc["edges"]:
            ds = ""
            if e.get("diff_summary"):
                d = e["diff_summary"]
                ds = f" | sim={d['line_similarity']} delta_lines={d['delta_lines']}"
            lines.append(f"- **Edge**: `{e['from_id']}` --`{e['relation']}`--> `{e['to_id']}` signals={e['signals']}{ds}")

    if identity.get("similarity_candidates"):
        lines.append("\n### Similarity Candidates (Kept Independent Unless Linked)")
        for sc in identity["similarity_candidates"][:10]:
            lines.append(f"- `{sc['path_a']}` ({sc['file_id_a']}) <-> `{sc['path_b']}` ({sc['file_id_b']}) Jaccard={sc['jaccard_similarity']}")

    if search_results:
        lines.append("\n## 4. Executed Workorder Searches (Intent-Aware Alias Forwarding)")
        for sr in search_results:
            lines.append(f"- **`{sr['query_id']}`** ({sr['status']}, intent={sr.get('query_intent')}): {sr['query']}")
            for h in sr["hits"][:3]:
                fwd = f" forwarded_from={h['forwarded_from_superseded']}" if h.get("forwarded_from_superseded") else ""
                lines.append(f"  - hit `{h['file_id']}` (`{h['source_rel_path']}`, {h['version_status']}, score={h['score']}{fwd}): `{h['excerpt'][:180]}`")
            if sr["blocked_matches"]:
                lines.append(f"  - blocked: `{json.dumps(sr['blocked_matches'], ensure_ascii=False)}`")

    if exceptions or identity.get("ambiguities"):
        lines.append("\n## 5. Exceptions, Ambiguities & Warnings")
        for ex in exceptions:
            lines.append(f"- `[{ex['severity']}]` `{ex['error_code']}` `{ex['path']}`: {ex['reason']} -> {ex['recovery_action']}")
        for amb in identity.get("ambiguities") or []:
            lines.append(f"- `[error]` `{amb['error_code']}` `{amb['source']}`: {json.dumps(amb, ensure_ascii=False)}")

    lines.append("""
## 6. Stage-2 Decision & Operation Schema (`/app/work/reviewed_decisions.json`)
Specify any recovery operations, version/split decisions, metadata updates, exact output-relative `custom_target_paths`, native `contract_field_values`, or full closed-schema `native_result`:
```json
{
  "operations": [
    {"action": "restore", "source": "mirror/renamed.md", "destination": "restored/Orion.md"}
  ],
  "version_decisions": [
    {"newer_file": "lab/orion_v2.md", "older_file": "lab/orion_v1.md", "relation": "administratively_supersedes", "reason": "Confirmed by admin notes"},
    {"relation": "separate_documents", "files": ["report_a.md", "report_b.md"], "reason": "Independent reports sharing template"}
  ],
  "resolved_ambiguities": [],
  "metadata_decisions": {},
  "custom_target_paths": {"lab/orion_v2.md": "archive/P7/My Report.PDF"},
  "contract_field_values": {},
  "native_result": null,
  "search_answers": [],
  "uncertainty_notes": []
}
```""")
    return queue, "\n".join(lines) + "\n"


def run_stage1(input_dir: pathlib.Path, work_dir: pathlib.Path, output_dir: pathlib.Path, expand_archives: Optional[bool] = None) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    op_log = output_dir / "operation_log.jsonl"
    if op_log.exists():
        op_log.unlink()

    tools = detect_available_tools()
    workorder = parse_workorder(input_dir)
    dir_template = load_directory_template(SCRIPT_DIR.parent / "templates" / "directory_template.yaml")
    meta_mapping = load_metadata_mapping(SCRIPT_DIR.parent / "templates" / "metadata_mapping.json")

    # Checkpoint 0: Immediate honest partial result.json BEFORE heavy extraction!
    ckpt0 = {
        "case_id": workorder["case_id"],
        "status": "partial",
        "stage": "checkpoint_0_workorder_parsed",
        "generated_at": utc_now_iso(),
        "summary": {"total_discovered": 0, "requirements_count": len(workorder["requirements"])},
        "artifacts": {},
        "sources": [],
        "uncertainty": [{"code": "IN_PROGRESS", "path": ".", "detail": "Workorder parsed; inventory and verification pending."}],
        "change_records": [],
    }
    write_json_atomic(output_dir / "result.json", ckpt0)
    write_json_atomic(work_dir / "workorder_plan.json", workorder)
    append_jsonl(op_log, {"event": "checkpoint_0", "case_id": workorder["case_id"], "requirements": len(workorder["requirements"]), "tools": tools})

    do_expand = (not workorder["rules"]["forbid_archive_expansion"]) if expand_archives is None else expand_archives
    inv = inventory_input_tree(
        input_dir,
        work_dir,
        op_log,
        expand_archives=do_expand,
        declared_permissions_policy=str(workorder["rules"].get("permissions_policy") or "") or None,
    )
    records = inv["records"]
    exceptions = list(inv["exceptions"])

    # Checkpoint 1: Inventory complete
    ckpt1 = {
        **ckpt0,
        "stage": "checkpoint_1_inventory_complete",
        "generated_at": utc_now_iso(),
        "summary": {"total_discovered": len(records), "exceptions_count": len(exceptions)},
        "sources": [r["rel_path"] for r in records],
    }
    write_json_atomic(output_dir / "result.json", ckpt1)
    write_json_atomic(work_dir / "immutable_inventory.json", {
        "case_id": workorder["case_id"],
        "input_dir": str(input_dir),
        "generated_at": utc_now_iso(),
        "control_files_excluded": inv["control_files"],
        "empty_directories": inv["empty_dirs"],
        "records": records,
        "exceptions": exceptions,
    })

    # Content extraction with (sha256, kind, is_corrupt, is_empty) cache key (ZERO cross-format pollution!) & shared 120s OCR budget
    ocr_budget = OCRBudget(max_total_seconds=120.0, max_pages_per_file=6)
    sha_extract_cache: Dict[Tuple[str, str, bool, bool], Dict[str, Any]] = {}
    extractions: Dict[str, Dict[str, Any]] = {}
    texts: Dict[str, str] = {}

    for r in records:
        fid = r["file_id"]
        if not r["readable"]:
            extractions[fid] = {"text": "", "pages": [], "xlsx_rows": [], "embedded_meta": {}, "method": "unreadable", "truncated": False, "eligible_for_content_equivalence": False, "warnings": [], "error": "unreadable"}
            texts[fid] = ""
            continue
        sha = r["sha256"]
        cache_key = (sha, r["sniff"]["detected_kind"], bool(r["sniff"].get("is_corrupt")), bool(r["sniff"].get("is_empty"))) if sha else None
        if cache_key and cache_key in sha_extract_cache:
            ext = json.loads(json.dumps(sha_extract_cache[cache_key]))
        else:
            ext = extract_document_content(pathlib.Path(r["abs_path"]), r["sniff"], ocr_budget=ocr_budget)
            if cache_key:
                sha_extract_cache[cache_key] = ext
        extractions[fid] = ext
        texts[fid] = ext.get("text") or ""

        if ext.get("error"):
            if r["sniff"].get("pdf_eof_missing") and ext.get("error") == "truncated_pdf_missing_eof":
                r["sniff"]["is_corrupt"] = True
                r["sniff"]["corrupt_reason"] = "truncated_pdf_missing_eof"
                exceptions.append({"error_code": "ERR_CORRUPT_FILE", "file_id": fid, "path": r["rel_path"], "severity": "error", "reason": "truncated_pdf_missing_eof (unrecoverable)", "recovery_action": "Provide intact PDF file copy.", "recorded_at": utc_now_iso()})
            else:
                exceptions.append({"error_code": "ERR_EXTRACTION_FAILED", "file_id": fid, "path": r["rel_path"], "severity": "warning", "reason": str(ext["error"]), "recovery_action": "Inspect file encryption/corruption.", "recorded_at": utc_now_iso()})
        if ext.get("truncated"):
            exceptions.append({"error_code": "WARN_CONTENT_TRUNCATED", "file_id": fid, "path": r["rel_path"], "severity": "warning", "reason": f"Content truncated during extraction ({ext.get('warnings')}); excluded from content-equivalence deduplication.", "recovery_action": "Inspect remaining pages/bytes directly if needed.", "recorded_at": utc_now_iso()})
        for w in ext.get("warnings") or []:
            if w.startswith("scanned_or_low_text_pages:"):
                exceptions.append({"error_code": "ERR_SCANNED_NO_TEXT", "file_id": fid, "path": r["rel_path"], "severity": "warning", "reason": f"PDF contains low/no text layer ({w}).", "recovery_action": "Run OCR with matching language pack on listed pages.", "recorded_at": utc_now_iso()})
            elif w == "ocr_global_budget_exhausted":
                exceptions.append({"error_code": "ERR_OCR_BUDGET_EXCEEDED", "file_id": fid, "path": r["rel_path"], "severity": "warning", "reason": "Global 120s OCR budget exhausted before completing remaining scanned pages.", "recovery_action": "Run targeted offline OCR on listed scanned pages.", "recorded_at": utc_now_iso()})
            elif w == "truncated_pdf_eof_recovered":
                exceptions.append({"error_code": "WARN_PDF_EOF_RECOVERED", "file_id": fid, "path": r["rel_path"], "severity": "warning", "reason": "PDF lacked trailing %%EOF marker but readable pages were recovered in read-only mode.", "recovery_action": "Verify PDF completeness against original source if needed.", "recorded_at": utc_now_iso()})

    # Refresh immutable_inventory.json after extraction so unrecoverable truncated PDFs carry updated is_corrupt flags!
    write_json_atomic(work_dir / "immutable_inventory.json", {
        "case_id": workorder["case_id"],
        "input_dir": str(input_dir),
        "generated_at": utc_now_iso(),
        "control_files_excluded": inv["control_files"],
        "empty_directories": inv["empty_dirs"],
        "records": records,
        "exceptions": exceptions,
    })

    # Provenance-tagged metadata + 4-entity identity & partial-order version DAG
    companion_index = extract_companion_metadata(records, extractions)
    metadata_map: Dict[str, Dict[str, Any]] = {}
    for r in records:
        fid = r["file_id"]
        mres = extract_provenance_metadata(r, extractions[fid], companion_index, meta_mapping)
        metadata_map[fid] = mres
        r["metadata_fields"] = mres["fields"]

    identity = build_library_identity(records, extractions, metadata_map)
    for amb_idx, amb in enumerate(identity.get("ambiguities") or [], 1):
        amb["issue_id"] = f"AMB-{amb_idx:02d}"
        exceptions.append({
            "issue_id": amb["issue_id"],
            "error_code": "ERR_AMBIGUOUS_BASENAME_REF",
            "file_id": None,
            "path": amb.get("source", ""),
            "candidates": amb.get("candidates", []),
            "severity": "error",
            "resolution_status": "unresolved",
            "reason": f"Ambiguous basename reference in admin note ({amb})",
            "recovery_action": "Specify relative path or adjudicate in reviewed_decisions.json.",
            "recorded_at": utc_now_iso(),
        })

    # Execute workorder searches immediately (alias-forwarding + metadata_map!)
    search_results = execute_library_searches(workorder["searches_and_questions"], records, texts, identity, metadata_map=metadata_map)

    review_queue, digest_md = _build_review_queue_and_digest(workorder, records, extractions, metadata_map, identity, exceptions, search_results)

    # Save Stage-1 immutable work artifacts for Stage-3 single-source-of-truth rebuild!
    write_json_atomic(work_dir / "extracted_evidence.json", {
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "ocr_budget": {"spent_s": round(ocr_budget.spent_seconds, 2), "pages": ocr_budget.pages_processed, "exhausted": ocr_budget.budget_exhausted},
        "extractions": extractions,
        "metadata_map": metadata_map,
    })
    write_json_atomic(work_dir / "proposed_actions.json", {
        "case_id": workorder["case_id"],
        "identity": identity,
        "search_results": search_results,
        "exceptions": exceptions,
        "directory_template": dir_template,
        "metadata_mapping_source": meta_mapping.get("loaded_from"),
    })
    write_json_atomic(work_dir / "review_queue.json", {"case_id": workorder["case_id"], "items": review_queue})
    write_text_atomic(work_dir / "review_digest.md", digest_md)
    write_json_atomic(work_dir / "steward_state.json", {
        "case_id": workorder["case_id"],
        "input_dir": str(input_dir),
        "work_dir": str(work_dir),
        "output_dir": str(output_dir),
        "tools": tools,
    })

    # Safe Early Checkpoint Materialization (resilient partial archive right after Stage 1, refined atomically in Stage 2!)
    from finalize_and_verify import _materialize_atomic  # noqa: E402
    early_repairs: List[Dict[str, Any]] = []
    early_mat = _materialize_atomic(records, metadata_map, identity, work_dir, output_dir, dir_template, {}, op_log, early_repairs)
    early_files = [
        {
            "file_id": r["file_id"],
            "document_id": identity["file_version_info"][r["file_id"]]["document_id"],
            "source_rel_path": r["rel_path"],
            "target_rel_path": early_mat["placements_by_id"][r["file_id"]]["target_rel_path"],
            "disposition": early_mat["placements_by_id"][r["file_id"]]["disposition"],
            "source_sha256": r["sha256"],
            "hash_verified": early_mat["placements_by_id"][r["file_id"]]["hash_verified"],
        }
        for r in records
    ]
    write_json_atomic(output_dir / "manifest.json", {
        "schema_version": "research-library-steward/v3-early",
        "case_id": workorder["case_id"],
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "accounting": {"total_discovered": len(records), **early_mat["counts"]},
        "files": early_files,
    })

    # Checkpoint 2: Stage 1 analysis + early safe materialization complete (honest partial until Stage 2 finalize!)
    ckpt2 = {
        "case_id": workorder["case_id"],
        "status": "partial",
        "stage": "checkpoint_2_stage1_early_materialized",
        "generated_at": utc_now_iso(),
        "summary": {
            "total_discovered": len(records),
            "early_materialized_count": early_mat["counts"].get("ingested", 0) + early_mat["counts"].get("quarantined", 0) + early_mat["counts"].get("deduplicated_alias", 0),
            "logical_documents": len(identity["documents"]),
            "exact_duplicate_groups": len(identity["exact_duplicate_groups"]),
            "alternate_representation_groups": len(identity["alternate_representation_groups"]),
            "requested_operations": len(workorder.get("requested_operations") or []),
            "searches_executed": len(search_results),
            "exceptions_count": len(exceptions),
        },
        "artifacts": {
            "library_root": "library/",
            "manifest": "manifest.json",
            "sha256sums": "SHA256SUMS.txt",
            "directory_tree": "directory_tree.txt",
            "review_digest": str(work_dir / "review_digest.md"),
        },
        "sources": [r["rel_path"] for r in records],
        "uncertainty": [{"code": ex["error_code"], "path": ex["path"], "detail": ex["reason"]} for ex in exceptions if ex["severity"] in ("warning", "error", "critical")],
        "change_records": [],
    }
    write_json_atomic(output_dir / "result.json", ckpt2)
    append_jsonl(op_log, {"event": "checkpoint_2_stage1_complete", "files": len(records), "early_materialized": ckpt2["summary"]["early_materialized_count"], "documents": len(identity["documents"])})

    return {
        "case_id": workorder["case_id"],
        "files_discovered": len(records),
        "early_materialized": ckpt2["summary"]["early_materialized_count"],
        "logical_documents": len(identity["documents"]),
        "requested_operations": len(workorder.get("requested_operations") or []),
        "searches_executed": len(search_results),
        "exceptions_detected": len(exceptions),
        "next_action": f"Inspect {work_dir / 'review_digest.md'}, write {work_dir / 'reviewed_decisions.json'} if needed, then run finalize_and_verify.py",
    }


def run_read_doc(work_dir: pathlib.Path, file_id: str, page: Optional[int] = None, offset: int = 0, max_chars: int = 4000) -> Dict[str, Any]:
    ev = json.loads((work_dir / "extracted_evidence.json").read_text(encoding="utf-8"))
    inv = json.loads((work_dir / "immutable_inventory.json").read_text(encoding="utf-8"))
    rec = next((r for r in inv["records"] if r["file_id"] == file_id or r["rel_path"] == file_id), None)
    if not rec:
        return {"error": f"File '{file_id}' not found"}
    ext = ev["extractions"].get(rec["file_id"]) or {}
    if page is not None and ext.get("pages"):
        pobj = next((p for p in ext["pages"] if p["page"] == page), None)
        full_t = pobj["text"] if pobj else ""
        sl = full_t[offset : offset + max_chars]
        return {"file_id": rec["file_id"], "rel_path": rec["rel_path"], "page": page, "offset": offset, "total_chars": len(full_t), "has_more": (offset + max_chars) < len(full_t), "text": sl}
    full_t = ext.get("text") or ""
    sl = full_t[offset : offset + max_chars]
    return {"file_id": rec["file_id"], "rel_path": rec["rel_path"], "method": ext.get("method"), "truncated": ext.get("truncated"), "offset": offset, "total_chars": len(full_t), "has_more": (offset + max_chars) < len(full_t), "text": sl}


def run_adhoc_query(work_dir: pathlib.Path, query: str, top_k: int = 5) -> Dict[str, Any]:
    inv = json.loads((work_dir / "immutable_inventory.json").read_text(encoding="utf-8"))
    ev = json.loads((work_dir / "extracted_evidence.json").read_text(encoding="utf-8"))
    prop = json.loads((work_dir / "proposed_actions.json").read_text(encoding="utf-8"))
    texts = {fid: (d.get("text") or "") for fid, d in ev["extractions"].items()}
    res = execute_library_searches([{"query_id": "ADHOC", "text": query, "source_locator": "cli:--query"}], inv["records"], texts, prop["identity"], top_k=top_k, metadata_map=ev.get("metadata_map"))
    return res[0]


def main() -> int:
    ap = argparse.ArgumentParser(description="Research Library Steward v3.0 — Command 1 read-only audit, identity & early checkpoint")
    ap.add_argument("--input", help="Input directory containing case.json, task.md, and library files")
    ap.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    ap.add_argument("--output", help="Output directory (e.g. /app/output)")
    ap.add_argument("--no-expand-archives", action="store_true", help="Inspect archives without expanding")
    ap.add_argument("--read-doc", default=None, help="Inspect full text of a file_id or rel_path from Stage-2 evidence")
    ap.add_argument("--page", type=int, default=None, help="Optional 1-based page number with --read-doc")
    ap.add_argument("--offset", type=int, default=0, help="Character offset for paginated --read-doc")
    ap.add_argument("--max-chars", type=int, default=4000, help="Maximum characters returned by --read-doc")
    ap.add_argument("--query", default=None, help="Run alias-forwarding search against Stage-2 index")
    ap.add_argument("--limit", type=int, default=5, help="Top-K results returned by --query")
    args = ap.parse_args()

    work_dir = pathlib.Path(args.work)
    if args.read_doc:
        print(json.dumps(run_read_doc(work_dir, args.read_doc, page=args.page, offset=args.offset, max_chars=args.max_chars), ensure_ascii=False, indent=2))
        return 0
    if args.query:
        print(json.dumps(run_adhoc_query(work_dir, args.query, top_k=args.limit), ensure_ascii=False, indent=2))
        return 0
    if not args.input or not args.output:
        ap.error("--input and --output are required for Stage 1.")

    expand_flag = False if args.no_expand_archives else None
    summary = run_stage1(pathlib.Path(args.input), work_dir, pathlib.Path(args.output), expand_archives=expand_flag)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
