---
name: research-kb-grounded-qa
description: "Answer scientific questions over multi-file, multi-version research libraries with SHA-256 deduplication, four-signal version resolution, page/paragraph/line evidence back-links, programmatic verbatim quote verification, and 5-tier honest uncertainty/abstention. Trigger for 科研知识库问答, 多文件检索, 带版本引用, 段落引用, 证据回链, 不确定性提示, library repair, searches/questions, or source-linked QA."
---

# Research Knowledge Base Grounded QA (`research-kb-grounded-qa`)

Deterministic-first Skill for version-aware scientific library auditing, coordinate-preserving indexing, multi-signal bilingual retrieval, claim-level source-linked QA, programmatic verbatim back-link verification, and honest abstention.

## Fast 3-Step Execution Protocol (Follow Strictly)

Always resolve `SKILL_DIR` first (default `/skills/weekly-skill`, or the directory containing this `SKILL.md`):

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
```

### Step 1 — Audit Library, Build Version-Aware Coordinate Index & Retrieve Evidence (1 Command)
Performs read-only inventory (permissions, symlinks, magic bytes, corrupt/scanned files), SHA-256 + normalized-text dedup, four-signal version DAG (reading administrative version notes), coordinate-preserving chunking (PDF page+paragraph + OCR cascade, MD/TXT/LaTeX section+paragraph+line_range, CSV/XLSX/DOCX/PPTX coordinates), dual-pool hybrid retrieval (canonical + superseded + admin notes), early `/app/output/result.json`, and `/app/work/qa_dossier.md`:

```bash
python3 "$SKILL_DIR/scripts/kb_index_and_retrieve.py" \
  --input /input \
  --work /app/work \
  --output /app/output
```

*(Optional targeted follow-up search at any time during Step 2)*:

```bash
python3 "$SKILL_DIR/scripts/kb_index_and_retrieve.py" \
  --output /app/output \
  --query "exact term, parameter, DOI, or alias"
```

### Step 2 — Synthesize Grounded Claim-Level Answers
1. Read `/input/case.json` and `/input/task.md` completely to confirm ALL questions, library repair/index requirements, and `output_contract` fields.
2. Read `/app/work/qa_dossier.md` carefully (including **Administrative Version Notes**, **Unreadable/Corrupt/Low-Text Files**, **Multi-Version Families**, and per-question retrieved canonical vs. superseded evidence packets).
3. If any question needs deeper context or wasn't auto-extracted from prose in `task.md`, run `--query` or inspect the exact source file under `/input` directly. Never assume file content from filenames or erroneous domain labels.
4. Write `/app/work/grounded_answers.json` strictly following the schema in Section 5 of `/app/work/qa_dossier.md` (also in `templates/qa_answer_template.json`):
   - Break each answer into atomic `claims[]`, each mapped 1-to-1 to exact `citations[]` with **verbatim substrings** (`verbatim_quote`) copied unaltered from the source file and exact coordinates (`file_path`, `version_label`, `page` / `section` / `paragraph_index` / `line_range` / `locator`).
   - Assign one of the 5 strict `support_status` values: `supported`, `partially_supported`, `conflicting_evidence`, `insufficient_or_absent`, `blocked_by_access_or_format`.
   - Use `contract_field_overrides` inside `/app/work/grounded_answers.json` to populate any custom `output_contract` keys declared in `/input/case.json`.

### Step 3 — Finalize & Run Mandatory 8-Gate Citation Back-Link Verification
Enrich SHA-256 & version metadata, render `/app/output/qa_report.md`, finalize `/app/output/qa_answers.json` and `/app/output/result.json`, and programmatically verify every single quote, coordinate, SHA-256, and version status against raw `/input` files:

```bash
python3 "$SKILL_DIR/scripts/verify_and_finalize_qa.py" \
  --work /app/work \
  --output /app/output
```

Also confirm standalone third-party replay:

```bash
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /input
```

**Do NOT finish until `citation_verification.json` reports `"overall_pass": true` (all gates passed, 100% of citations verified verbatim!).** If Gate G4 (`QUOTE_NOT_FOUND` / `COORD_MISMATCH`) or Gate G5 (unflagged `superseded` citation) fails, inspect the exact error, fix `/app/work/grounded_answers.json`, and re-run Step 3.

---

## Non-Negotiable Grounding, Version & Abstention Rules
1. **Zero Hallucinated Citations**: Every `verbatim_quote` MUST exist verbatim at the declared `file_path` + `page`/`paragraph_index`/`line_range`. Gate G4 re-opens the source file to verify this deterministically.
2. **Version Hygiene (`P1 Admin Notes > P2 Internal Markers > P3 Diff > P4 Filename/mtime`)**: Never cite a `superseded` or `draft_or_preprint` file as `primary_evidence` when a newer `canonical_current` version exists. If noting historical differences, cite canonical as `primary_evidence` and old version as `citation_role: "historical_comparison"`.
3. **Dare to Abstain**: When the library has no direct basis for a question, explicitly declare `support_status: "insufficient_or_absent"`, state clearly that the knowledge base contains no evidence, and populate `missing_evidence` + `searched_scope`.
4. **Access & Format Honesty**: When a relevant file exists by path/title/metadata but is permission-denied (`chmod 000`), corrupt, encrypted, or scanned without OCR text, declare `support_status: "blocked_by_access_or_format"`, list `blocked_files`, and specify `recovery_action`. Never invent contents from unreadable files.

## Key Deliverables Produced Under `/app/output/`
- `result.json` — Contract-complete top-level output (`case_id`, all `output_contract` fields, `status`, `summary`, `answers`, `artifacts`, `sources`, `uncertainty`, `change_records`, `verification`)
- `qa_answers.json` & `qa_report.md` — Structured claim-level answers and readable citation report
- `citation_verification.json` — Deterministic 8-gate back-link, coordinate & version-hygiene verification proof
- `corpus_inventory.json`, `metadata_catalog.csv`, `directory_tree.txt`, `SHA256SUMS.txt`, `version_lineage.json`, `evidence_index.json` — Complete audited corpus, hashes & coordinate index
- `retrieval_candidates.json`, `retrieval_trace.jsonl` — Reproducible retrieval scores & alerts per query
- `exceptions_and_recovery.json`, `operation_log.jsonl`, `replay_qa.py` — Honest exception ledger and independent replay verifier

## Included Reference Resources
- Answer schema template: `templates/qa_answer_template.json`
- Retrieval weights & abstention config: `templates/retrieval_config.json`
- Output JSON schema: `schemas/qa_result_schema.json`
- Citation grammar & 5-tier uncertainty spec: `references/citation_and_abstention_spec.md`
- Exception & conflict playbook: `references/exception_recovery_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
