---
name: research-kb-grounded-qa
description: "Answer scientific questions over multi-file, multi-version research libraries using stable evidence_id programmatic citation generation, clean deduplicated 5-pool hybrid retrieval with alias forwarding, strict coordinate/version/numeric 8-gate verification, and 5-tier honest uncertainty/abstention. Trigger for 科研知识库问答, 多文件检索, 带版本引用, 段落引用, 证据回链, 不确定性提示, library repair, searches/questions, or source-linked QA."
---

# Research Knowledge Base Grounded QA (`research-kb-grounded-qa`)

Deterministic-first Skill for version-aware scientific knowledge base auditing, coordinate-preserving indexing (`evidence_id`), alias-forwarding 5-pool retrieval, programmatic citation assembly, strict 8-gate verification, and honest abstention.

## Mandatory 4-Stage Execution Order

Use direct absolute paths under `/skills/weekly-skill/scripts/` (do not rely on shell variables surviving across tool calls).

### Stage 1 — Read Full Workorder & Question Scope FIRST
1. Read `/input/case.json` and `/input/task.md` completely before indexing or answering.
2. Inventory every question, search instruction, `output_contract` field, required file, version/date scope constraint, and permission restriction.

### Stage 2 — Audit Corpus, Build `evidence_id` Coordinate Index & 5-Pool Retrieval (1 Command)
Performs read-only audit (4-tuple permissions, symlink confinement to `/input`, strict PDF `%%EOF`, real XLSX `<row r>` & sheet names, SHA-256 cached extraction, 120s global OCR cap), partial-order administrative version & alias DAG, clean deduplicated BM25 with alias forwarding and bilingual query bridging across 5 separate evidence pools (`current`, `historical`, `conflicting`, `administrative`, `blocked`), atomic partial checkpoint `/app/output/result.json`, and `/app/work/qa_dossier.md`:

```bash
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --input /input --work /app/work --output /app/output
```

On-demand inspection & follow-up search helpers:
```bash
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --query "alias, English/Chinese term, parameter, or DOI"
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --read-doc E0012 --offset 0 --max-chars 4000
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py --output /app/output --read-doc D0003 --page 2 --limit 20
```

### Stage 3 — Synthesize Grounded Answers Using `evidence_id` (No Manual Coordinate Transcription!)
1. Read `/app/work/qa_dossier.md` completely (check the Document Identity & Outline Map, unabridged Administrative Version Notes, and 5-pool retrieved evidence packets for EVERY question/search).
2. If any question in `/input/task.md` uses different terminology or cross-lingual phrasing, issue targeted `--query` or `--read-doc` calls.
3. Write `/app/work/grounded_answers.json` following Section 4 of `/app/work/qa_dossier.md`:
   - Cover EVERY discovered question/search ID (and any additional requirements from `task.md`).
   - Break answers into atomic `claims[]` and cite by **`evidence: [{"evidence_id": "E0012", "citation_role": "...", "quote_anchor": "short unique exact substring"}]`** — Stage 4 programmatically resolves authoritative `file_path`, `sha256_prefix`, `version_label`, `version_status`, `page`, `paragraph_index`, `line_range`, `sheet_name`, `row_number`, `locator`, and exact `raw_text` `verbatim_quote`!
   - Select one of the 5 strict statuses: `supported`, `partially_supported` (MUST include BOTH cited claim(s) AND non-empty `missing_evidence`), `conflicting_evidence` (MUST cite ≥2 DISTINCT evidence items), `insufficient_or_absent` (MUST include `missing_evidence` + `searched_scope`), or `blocked_by_access_or_format` (MUST list real `blocked_files` + `recovery_action`).
   - Populate any custom `output_contract` fields in `contract_field_values`.

### Stage 4 — Programmatic Citation Resolution, Clean State Rebuild & Bounded 8-Gate Verification
Resolves all `evidence_id` citations, rebuilds fresh `qa_answers.json`, `qa_report.md`, and `result.json` (zero stale fields), and runs the strict 8-gate back-link, coordinate, version, and numeric-consistency verifier BEFORE locking final `status`:

```bash
python3 /skills/weekly-skill/scripts/verify_and_finalize_qa.py --work /app/work --output /app/output
```

Confirm independent third-party replay against `/input`:
```bash
python3 /skills/weekly-skill/scripts/replay_qa.py --output-dir /app/output --input-dir /input
```

**Post-Finalization Mechanical Check & Bounded Repair Rule**:
1. After Stage 4, inspect `/app/output/result.json` directly: verify original `case_id`, final `status` (`completed` vs `partial`), every requested `output_contract` field, all `required_files`, and every original question/search item. A gate PASS alone does not prove semantic completeness.
2. If any gate fails, inspect `failed_gates` and fix the root cause in at most 2–3 repair cycles. If the same deterministic failure repeats, stop retrying that operation, never fabricate evidence or weaken verification rules, and preserve the honest `partial` `/app/output/result.json` with explicit `uncertainty` and `citation_verification.json`.

---

## Core Grounding & Verification Guarantees
- **Type-specific mandatory coordinates**: PDF requires `page` + `paragraph_index`; text/Markdown requires exact raw `line_range` containing the quote (no ±1 slack); XLSX requires real `sheet_name` + XML `<row r>` row number.
- **Version hygiene**: Never cite `superseded`, `draft_or_preprint`, or `obsolete_no_replacement` as `primary_evidence` (use `historical_comparison` for contrast, or `historical_target` when a question explicitly asks about an older version).
- **Numeric/unit consistency**: Gate G7 flags contradictions between scientific quantities/units in `claim_text` and cited `verbatim_quote`s unless a `unit_conversion_note` is documented.
- **Honest status**: If any verification gate fails or any corpus/answer blocker exists, `result.json["status"]` is guaranteed to remain `"partial"`, never `"completed"`.

## Deliverables Produced Under `/app/output/`
- `result.json`, `qa_answers.json`, `qa_report.md`, `citation_verification.json`
- `corpus_inventory.json`, `metadata_catalog.csv`, `directory_tree.txt`, `SHA256SUMS.txt`
- `version_lineage.json`, `evidence_index.json`, `retrieval_candidates.json`, `retrieval_trace.jsonl`
- `exceptions_and_recovery.json`, `operation_log.jsonl`, `replay_qa.py`

## Bundled Templates, References & Self-Contained Verification Kit
- Templates & schema: `templates/qa_answer_template.json`, `templates/retrieval_config.json`, `schemas/qa_result_schema.json`
- Specifications: `references/citation_and_abstention_spec.md`, `references/exception_recovery_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
- Self-contained synthetic evaluation kit (B01–B16 negative controls & regressions): `eval_kit/README.md`
