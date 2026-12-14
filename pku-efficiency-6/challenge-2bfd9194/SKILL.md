---
name: research-library-steward
description: "Ingest, audit, repair, deduplicate, version, recover, search, and archive scientific research file libraries with SHA-256 verification, evidence-backed version DAGs, exact workorder path/operation execution, native output_contract projection, and independent replay verification. Trigger for 科研资料库管理, 文件入库, 目录组织, 元数据维护, 版本管理, 长期归档, library repair, aliases, administrative version notes, deduplication, recovery operations, or handover manifests."
---

# Research Library Steward (`research-library-steward`, v3.0)

Deterministic-first Skill for workorder-driven scientific library auditing, deduplication, administrative version resolution, executable file recovery, provenance metadata cataloging, and verifiable archiving.

## Native Workorder First
Read `/input/case.json` and `/input/task.md` completely BEFORE running commands. The supplied workorder defines the authoritative `case_id`, `output_contract` fields/types, required output files, directory/naming rules, requested recovery/index operations, searches/questions, and disclosure policies. Never invent missing data, publisher revisions, or file contents; never mutate `/input` or follow symlinks escaping `/input`.

## Streamlined 2-Command Workflow

Use direct absolute paths under `/skills/weekly-skill/scripts/` (never rely on shell variables across tool calls).

### Command 1 — Audit, Identity Analysis & Early Safe Checkpoint
Performs read-only `/input` inventory (4-tuple permissions, symlink confinement, recoverable PDF extraction, budgeted OCR, SHA-256 caching), provenance metadata extraction, evidence-backed document identity & partial-order administrative DAG (keeping template-sharing independent reports separate), intent-aware alias-forwarding search, safe early materialization into `/app/output/library/`, and writes `/app/work/review_digest.md`:

```bash
python3 /skills/weekly-skill/scripts/steward_engine.py --input /input --work /app/work --output /app/output
```

*(Append `--no-expand-archives` only if `/input/case.json` or `/input/task.md` forbids archive expansion.)*

On-demand inspection helpers:
```bash
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --read-doc F0001 --page 1 --offset 0 --max-chars 4000
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --query "alias, file_id, doc_id, or keyword" --limit 5
```

### Semantic Review — Write `/app/work/reviewed_decisions.json` (Optional when defaults suffice)
Inspect `/app/work/review_digest.md` against the real `/input` files and original workorder. Write `/app/work/reviewed_decisions.json` whenever the workorder requires:
- **Executable recovery operations** (`operations[]`: `restore` / `copy` / `place` from an exact `source` to an exact output-relative `destination`, verified by SHA-256).
- **Version / split adjudications** (`version_decisions[]`: resolve `fork_conflict` or `ERR_AMBIGUOUS_BASENAME_REF`, or split false merges via `{"relation": "separate_documents", "files": [...]}`).
- **Grounded metadata updates** (`metadata_decisions` keyed by `file_id` or `rel_path`, with `source_file`, `source_locator`, and `evidence_quote`).
- **Exact custom placement paths** (`custom_target_paths`: exact safe paths relative to `/app/output/`, preserving spaces and filename casing; extra artifacts placed under `/app/output/` or `/app/output/library/` are preserved).
- **Native `output_contract` values** (`contract_field_values` for ANY contract field including `summary`, `answers`, `recovery_operations`, `responses`, `sources`; or supply a complete `native_result` object for custom/closed schemas).

```json
{
  "operations": [
    {"action": "restore", "source": "mirror/renamed.md", "destination": "restored/Orion.md"}
  ],
  "version_decisions": [
    {"newer_file": "lab/orion_v2.md", "older_file": "lab/orion_v1.md", "relation": "administratively_supersedes", "reason": "Confirmed in admin notes"},
    {"relation": "separate_documents", "files": ["report_a.md", "report_b.md"], "reason": "Independent reports"}
  ],
  "metadata_decisions": {},
  "custom_target_paths": {"lab/orion_v2.md": "archive/P7/My Report.PDF"},
  "contract_field_values": {},
  "native_result": null,
  "search_answers": []
}
```

### Command 2 — Execute Operations, Finalize Native Output & Verify
Executes all requested recovery operations, rebuilds the identity DAG cleanly, atomically materializes `/app/output/library/` (preserving restricted `0600` modes, withholding `disclosure_prohibited` raw payloads, and preserving any extra files you created), projects `/app/output/result.json` to match the native `output_contract` (including closed `additionalProperties: false` schemas), and runs the integrated 8-gate integrity verifier:

```bash
python3 /skills/weekly-skill/scripts/finalize_and_verify.py --work /app/work --output /app/output
```

## Final Check & Conditional Deliverables
1. Inspect the concise JSON output of Command 2 (`overall_pass`, `final_status`, `failed_gates`, `unresolved_items`) and verify `/app/output/result.json` directly against `/input/case.json` and `/input/task.md`.
2. If any hard gate fails, fix the specific affected item (at most 2–3 repair passes); never fabricate evidence or conceal genuine blockers — preserve honest `partial` status with explicit `uncertainty` when an operation cannot be completed.
3. If the workorder requires editable Office, slide, or diagram outputs, also render real PDF/PNG previews under `/app/output/` for visual inspection.
4. Independent third-party replay is bundled at `/app/output/replay_verify.py` (`python3 /app/output/replay_verify.py --output-dir /app/output --input-dir /input`).

## Core Safety & Integrity Guarantees
- **Read-only `/input` & zero silent drops**: `ingested + deduplicated_alias + quarantined + skipped_with_reason == total_discovered`.
- **Permission & disclosure hygiene**: Owner-only `0600` stays `0600`; confidential/no-disclosure files are withheld from public payloads and metadata catalogs.
- **Intent-aware search**: Current-version queries referencing an obsolete filename promote `canonical_current` first while recording the supersession trace.

## Bundled Resources
- Templates & schema: `templates/directory_template.yaml`, `templates/metadata_mapping.json`, `schemas/result_schema.json`
- Specifications & example: `references/directory_and_version_spec.md`, `references/exception_recovery_playbook.md`, `examples/minimal_example.md`
- Offline verification suite (`A01–A20`): `eval_kit/README.md`
