---
name: research-library-steward
description: "Ingest, repair, deduplicate, version, search, and archive scientific research file libraries with SHA-256 integrity, four-entity identity, partial-order administrative versioning, provenance-tagged metadata, atomic materialization, and independent 8-gate replay verification. Trigger for 科研资料库管理, 文件入库, 目录组织, 元数据维护, 版本管理, 长期归档, library repair, aliases, administrative version notes, deduplication, or handover manifests."
---

# Research Library Steward (`research-library-steward`)

Deterministic-first Skill for workorder-driven scientific library repair, ingestion, deduplication, administrative version resolution, provenance metadata cataloging, and verifiable archiving.

## Mandatory 4-Stage Execution Order

Use direct absolute paths under `/skills/weekly-skill/scripts/` (never rely on shell variables surviving across tool calls).

### Stage 1 — Read Full Workorder FIRST (Before Running Anything)
1. Read `/input/case.json` and `/input/task.md` completely.
2. Identify every requested operation, `output_contract` field, required output file, directory/naming constraint, search/question item, permission/access restriction, and whether archive expansion is forbidden.

### Stage 2 — Run Read-Only Audit, Identity Analysis & Early Checkpoint (1 Command)
Performs read-only `lstat` inventory (with symlink confinement and 4-tuple permission checks), SHA-256 caching, budgeted OCR, multi-format extraction (PDF/OOXML/MD/CSV/TSV/JSON/BibTeX/XLSX), 4-entity identity & partial-order administrative DAG analysis, alias-forwarding search execution, and writes atomic partial checkpoint `/app/output/result.json` + `/app/work/review_digest.md` + `/app/work/review_queue.json`:

```bash
python3 /skills/weekly-skill/scripts/steward_engine.py --input /input --work /app/work --output /app/output
```

*(Append `--no-expand-archives` only if `/input/case.json` or `/input/task.md` forbids archive expansion.)*

Useful on-demand inspection helpers during review:
```bash
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --read-doc F0001 --page 1 --offset 0 --max-chars 4000
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --query "alias, file_id, doc_id, or keyword" --limit 5
```

### Stage 3 — Complete Semantic Review & Write `/app/work/reviewed_decisions.json`
1. Read `/app/work/review_digest.md` and `/app/work/review_queue.json` completely.
2. Always complete semantic review (even if confirming automated defaults, set `"review_completed": true`):
   - Adjudicate any `fork_conflict`, `obsolete_no_replacement`, or `ERR_AMBIGUOUS_BASENAME_REF` using actual file contents and administrative version notes (never invent publisher revisions or guess from filenames).
   - Provide exact `evidence_quote` + `source_file` + `source_locator` for any `metadata_decisions` (ungrounded overrides are rejected by Stage 4).
   - Populate every custom `output_contract` field in `contract_field_values` (and `search_answers` if the workorder requires answers) with genuine computed/verified content — placeholders fail Gate G7.
   - If the workorder specifies custom target paths, list them in `custom_target_paths`; if it requests an extra artifact file under `/app/output/`, produce it before Stage 4.

### Stage 4 — Atomic Materialization, Single-State Rebuild & Bounded Verification
Rebuilds the identity graph cleanly from scratch, atomically materializes `/app/output/library/` via staging, dual-hashes every `.alias.json` pointer (`pointer_sha256` + `resolved_payload_sha256`), writes all manifests/CSVs/logs/reports, and runs the independent 8-gate verifier:

```bash
python3 /skills/weekly-skill/scripts/finalize_and_verify.py --work /app/work --output /app/output
```

Confirm independent third-party replay against `/input`:
```bash
python3 /skills/weekly-skill/scripts/replay_verify.py --output-dir /app/output --input-dir /input
```

**Post-Finalization Mechanical Check & Bounded Repair Rule**:
1. After Stage 4, inspect `/app/output/result.json` directly: confirm original `case_id`, final `status` (`completed` vs `partial`), every requested `output_contract` field, all `required_files`, and every original workorder task item. A gate PASS alone does not prove semantic completeness.
2. If any gate fails, inspect `failed_gates` and fix the root cause in at most 2–3 repair cycles. If the same deterministic failure repeats, stop retrying that operation, never weaken verification rules or fabricate evidence, and preserve the honest `partial` `/app/output/result.json` with explicit `uncertainty` and `exceptions_and_recovery.json`.

---

## Core Grounding & Safety Rules
- **Never mutate `/input`** and never follow symlinks escaping `/input`.
- **Never widen restricted permissions** (e.g. `0600` stays `0600`); record `posix_mode`, `declared_access_policy`, `effective_readability`, and `authorized_for_disclosure` separately.
- **Zero silent drops**: `ingested + deduplicated_alias + quarantined + skipped_with_reason == total_discovered`, verified independently against `/input`.
- **Separate administrative version status from scientific revision**: distinguish `administratively_supersedes`, `content_revision_of`, `exact_duplicate_of`, `alias_of`, `alternate_representation_of`, and `conflicts_with`. Allow `canonical_file_id = null` for obsolete singletons or unresolved conflicts.

## Deliverables Produced Under `/app/output/`
- `result.json`, `verification_report.json`, `requirement_coverage.json`, `handover_report.md`
- `library/` (`canonical/`, `versions_archive/`, `duplicates_aliases/`, `conflicts_review/`, `admin_notes/`, `quarantine/`)
- `manifest.json`, `metadata_catalog.json`, `metadata_catalog.csv`, `version_lineage.json`
- `SHA256SUMS.txt`, `directory_tree.txt`, `archive_handover_card.json`
- `search_results.json`, `repair_actions.jsonl`, `exceptions_and_recovery.json`, `operation_log.jsonl`, `replay_verify.py`

## Bundled Templates, References & Self-Contained Verification Kit
- Templates & schema: `templates/directory_template.yaml`, `templates/metadata_mapping.json`, `schemas/result_schema.json`
- Specifications: `references/directory_and_version_spec.md`, `references/exception_recovery_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
- Self-contained synthetic evaluation kit (A01–A16 negative controls & regressions): `eval_kit/README.md`
