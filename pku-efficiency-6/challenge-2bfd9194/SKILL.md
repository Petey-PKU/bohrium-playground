---
name: research-library-steward
description: "Ingest, audit, deduplicate, version, repair, and archive scientific research file libraries with SHA-256 integrity, field-level metadata provenance, four-signal version DAGs, exception/recovery ledgers, and independent replay verification. Trigger for 科研资料库管理, 文件入库, 目录组织, 元数据维护, 版本管理, 长期归档, library repair, aliases, administrative version notes, deduplication, or handover manifests."
---

# Research Library Steward (`research-library-steward`)

Deterministic-first Skill for scientific file ingestion, directory normalization, provenance-tagged metadata cataloging, content-based deduplication, four-signal version lineage management, and verifiable long-term archiving.

## Fast 3-Step Execution Protocol (Follow Strictly)

Always locate `SKILL_DIR` first (default `/skills/weekly-skill`, or the directory containing this `SKILL.md`):

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
```

### Step 1 — Run Deterministic Ingestion, Audit & Early Checkpoint (1 Command)
Read-only inventory of `/input`, magic-byte sniffing, PDF/OCR/Office/text extraction, companion table cross-check, SHA-256 + normalized-text deduplication, four-signal version DAG, non-destructive materialization into `/app/output/library/`, post-copy SHA-256 verification, and early contract-compliant `/app/output/result.json`:

```bash
python3 "$SKILL_DIR/scripts/steward_engine.py" \
  --input /input \
  --work /app/work \
  --output /app/output
```

*(Never mutate `/input`. If the case explicitly forbids archive expansion, append `--no-expand-archives`.)*

### Step 2 — Semantic Review of Actual Files, Case Contract & Admin Notes
1. Read `/input/case.json` and `/input/task.md` completely to check every case-specific rule, directory/naming constraint, required output file, and `output_contract` field.
2. Read `/app/work/llm_review_digest.md` (which extracts all detected administrative version notes, multi-file families, `WARN_FILENAME_CONTRADICTS_CONTENT`, metadata conflicts, and exceptions).
3. Inspect any ambiguous source files directly from `/input` when needed (never guess metadata or version priority from filenames or erroneous domain labels — actual files and primary papers are ground truth).
4. If the case requires custom `output_contract` structures, additional narrative/index files, nuanced version adjudication from natural-language admin notes, or metadata corrections grounded in source text, write `/app/work/llm_overrides.json` following the schema at the end of `/app/work/llm_review_digest.md` (and produce any extra case-required files under `/app/output/`).
   - If the case explicitly asks for an editable Office/slide/diagram artifact, also render a real PDF/PNG preview using preinstalled container tools listed in `environment/resources.yaml` (e.g., `soffice` + `pdftoppm`).

### Step 3 — Finalize & Run Mandatory 8-Gate Verification
Merge `/app/work/llm_overrides.json` (if created), finalize `/app/output/result.json` + `/app/output/handover_report.md`, and run the deterministic 8-gate verifier:

```bash
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /app/work \
  --output /app/output
```

Also verify independent third-party replay inside `/app/output`:

```bash
python3 /app/output/replay_verify.py --output-dir /app/output
```

**Do NOT finish until `verification_report.json` reports `"overall_pass": true` (8/8 gates passed).** If any gate fails, read its `issues` array, fix the root cause, and re-run Step 3.

---

## Non-Negotiable Grounding & Honesty Rules
1. **Zero Silent Skipping**: Every discovered file MUST satisfy `ingested + deduplicated_alias + quarantined + skipped_with_reason == total_discovered`. Permission-denied directories/files (`chmod 000`), broken symlinks, corrupt/truncated files, empty files, scanned PDFs without text layers, and unsafe archive entries MUST be explicitly logged in `exceptions_and_recovery.json` with concrete recovery actions.
2. **Content Over Filename**: Deduplication uses SHA-256 and NFKC normalized text hashing; version priority strictly follows `P1 Admin Version Notes > P2 Internal Document Markers > P3 Structural Diff > P4 Filename/mtime`. Never overwrite same-named files — preserve every version or disambiguate with `__{sha256[:8]}`.
3. **Provenance-Tagged Metadata**: Every non-null metadata value MUST carry `source_file`, `source_locator`, and `method`. Missing fields MUST stay `null` with `missing_reason`; never fabricate authors, years, DOIs, or project IDs from filenames.
4. **Honest Status**: Set `status: "partial"` whenever unresolved errors, unreadable items, or fork conflicts remain; only set `"completed"` when every item is cleanly resolved and all `output_contract` fields are populated.

## Key Deliverables Produced Under `/app/output/`
- `result.json` — Contract-complete top-level output (`case_id`, all `output_contract` fields, `status`, `summary`, `artifacts`, `sources`, `uncertainty`, `change_records`, `verification`)
- `library/` — Non-destructively materialized directory tree (`canonical/`, `versions_archive/`, `duplicates_aliases/`, `conflicts_review/`, `admin_notes/`, `quarantine/`)
- `manifest.json` — Complete per-file audit record (permissions, magic-byte sniff, pre/post SHA-256, disposition, lineage, metadata)
- `metadata_catalog.json` & `metadata_catalog.csv` — Provenance-tagged metadata catalog + companion label conflict log
- `version_lineage.json` — Document families, DAG edges (`supersedes`, `exact_duplicate_of`, `content_alias_of`, `fork_conflict_with`), diff summaries, admin directives, filename warnings
- `SHA256SUMS.txt` & `directory_tree.txt` — Independently checkable checksums and layout
- `exceptions_and_recovery.json` & `archive_handover_card.json` — Structured exception ledger and handover card
- `operation_log.jsonl`, `handover_report.md`, `verification_report.json`, `replay_verify.py` — Full reproducible audit trail

## Included Reference Resources
- Directory & naming template: `templates/directory_template.yaml`
- Metadata field dictionary: `templates/metadata_mapping.json`
- Output JSON schema: `schemas/result_schema.json`
- Four-signal version & 6-element specification: `references/directory_and_version_spec.md`
- 11-class exception & recovery playbook: `references/exception_recovery_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
