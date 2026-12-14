---
name: research-kb-grounded-qa
description: "Answer scientific questions over multi-file, multi-version research libraries using coordinate-preserving evidence_id indexing, deduplicated 5-pool alias-forwarding retrieval, programmatic verbatim citation assembly, native output_contract projection, and 5-tier honest abstention. Trigger for 科研知识库问答, 多文件检索, 带版本引用, 段落引用, 证据回链, 不确定性提示, library repair, searches/questions, or source-linked QA."
---

# Research Knowledge Base Grounded QA (`research-kb-grounded-qa`, v3.0)

Deterministic-first Skill for version-aware scientific knowledge base auditing, coordinate-preserving `evidence_id` indexing, alias-forwarding 5-pool retrieval, programmatic verbatim citation assembly, native contract projection, and honest 5-tier abstention.

## Native Workorder First
Read `/input/case.json` and `/input/task.md` completely BEFORE answering. The supplied workorder defines the authoritative `case_id`, exact questions/searches, `output_contract` fields/types (including closed schemas), required files, version/date scope, and disclosure rules. Never fabricate quotes, coordinates, or contents of unreadable/restricted files.

## Streamlined 2-Command Workflow

Use direct absolute paths under `/skills/weekly-skill/scripts/` (never rely on shell variables across tool calls).

### Command 1 — Audit Corpus, Index `evidence_id` Coordinates & Retrieve Evidence
Performs read-only `/input` inventory (4-tuple permissions, symlink confinement, recoverable PDF extraction, budgeted OCR, real XLSX XML `<row r>`, CSV physical lines, disclosure isolation), partial-order administrative version & alias DAG, clean deduplicated 5-pool BM25 retrieval (with alias routing decoupled from abstention alerts), writes an early checkpoint `/app/output/result.json`, and creates a compact deduplicated `/app/work/qa_dossier.md`:

```bash
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --input /input --work /app/work --output /app/output
```

On-demand follow-up retrieval & inspection helpers:
```bash
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --query "alias, English/Chinese term, parameter, or DOI"
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --read-doc E0012 --offset 0 --max-chars 4000
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --read-doc D0003 --char-offset 6000 --max-chars 4000
```

### Synthesize Grounded Answers — Write `/app/work/grounded_answers.json`
Read `/app/work/qa_dossier.md` (Document Map, Administrative Version Notes, per-question Evidence Pointers, and the Deduplicated Evidence Bank where each `evidence_id` appears once). Then write `/app/work/grounded_answers.json`:
- Cite by **`evidence_id`** (e.g. `"E0012"` or `{"id": "E0012", "role": "primary_evidence"}`; omitting `quote_anchor` cleanly quotes the entire chunk — Command 2 auto-fills `file_path`, `sha256_prefix`, `version_label`, `version_status`, `page`/`paragraph_index`/`line_range`/`sheet_name`/`row_number`, `locator`, and exact `verbatim_quote`).
- Use the 5 strict statuses (auto-inferred when unambiguous): `supported`, `partially_supported` (cited claim + `missing`), `conflicting_evidence` (≥2 distinct evidence units), `insufficient_or_absent` (`missing` + `searched`), or `blocked_by_access_or_format` (real unindexed `blocked` files + `recovery`).
- If `task.md` or administrative notes resolve a `fork_conflict`, include a grounded `version_decisions` entry.
- Populate ANY case-declared `output_contract` fields in `contract_field_values` (including `summary`, `responses`, `answers`, `sources`, `verification`), OR provide an exact `native_result` object when `case.json` defines a custom/closed schema.

```json
{
  "answers": [
    {"id": "Q1", "answer": "Current exposure is 30 ms (v2), updated from 20 ms (v1).", "evidence": [{"id": "E0008", "role": "historical_comparison"}, {"id": "E0010", "role": "primary_evidence"}]},
    {"id": "Q2", "answer": "East region exposure is 21 ms.", "evidence": ["E0014"]},
    {"id": "Q3", "support_status": "insufficient_or_absent", "answer": "No ambient humidity data in the library.", "missing": "Ambient humidity measurements", "searched": ["All supplied files"]}
  ],
  "version_decisions": [],
  "contract_field_values": {},
  "native_result": null
}
```

### Command 2 — Resolve Citations, Project Native Output & Verify
Programmatically resolves all `evidence_id` citations, applies any grounded `version_decisions`, writes `/app/output/qa_answers.json`, `/app/output/qa_report.md`, `/app/output/citation_verification.json`, and projects `/app/output/result.json` cleanly to the native `output_contract` (including closed `additionalProperties: false` schemas), then runs the integrated 8-gate integrity verifier:

```bash
python3 /skills/weekly-skill/scripts/verify_and_finalize_qa.py --work /app/work --output /app/output
```

## Final Check & Conditional Deliverables
1. Inspect Command 2's JSON summary (`overall_pass`, `final_status`, `verified_citations`, `failed_gates`, `warnings`) and verify `/app/output/result.json` directly against `/input/case.json` and `/input/task.md`.
2. Fix any hard gate failure (`failed_gates`) and review advisory `warnings` (such as `QUANTITY_REVIEW` or `UNIT_REVIEW`) in at most 2–3 repair passes. Never fabricate citations or weaken honesty; preserve `partial` when a required answer is genuinely blocked.
3. If the workorder requests editable Office, slide, or diagram outputs, also render real PDF/PNG previews under `/app/output/` for visual inspection.
4. Independent third-party replay is bundled at `/app/output/replay_qa.py` (`python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /input`).

## Core Grounding & Verification Guarantees
- **Hard integrity gates**: Exact source file, 12-hex `sha256_prefix`, `version_label`, type-specific coordinates (PDF `page`+`paragraph_index`, raw text/CSV `line_range`, XLSX `sheet_name`+XML `row_number`), zero disclosure leaks, zero superseded-as-primary errors, and exact native contract compliance.
- **Advisory semantic reviews**: Heuristic quantity/unit checks and historical-phrasing notices emit actionable `warnings[]` without falsely rejecting valid comparisons or table-header units.

## Bundled Resources
- Templates & schema: `templates/qa_answer_template.json`, `templates/retrieval_config.json`, `schemas/qa_result_schema.json`
- Specifications & example: `references/citation_and_abstention_spec.md`, `references/exception_recovery_playbook.md`, `examples/minimal_example.md`
- Offline verification suite (`B01–B20`): `eval_kit/README.md`
