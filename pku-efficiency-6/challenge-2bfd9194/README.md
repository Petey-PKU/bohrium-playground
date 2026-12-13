# Research Library Steward v2.0 (`challenge-2bfd9194`)

A deterministic-first, workorder-driven Agent Skill for scientific file library repair, four-entity identity modeling, partial-order administrative version management, provenance-tagged metadata cataloging, alias-forwarding search, atomic archiving, and independent 8-gate replay verification.

## v2.0 Architecture
```text
Stage 1: Read full /input/case.json & /input/task.md (workorder rules, contract, searches, permissions)
   │
   ▼  Stage 2: /skills/weekly-skill/scripts/steward_engine.py (pure read-only audit + Checkpoints 0/1/2)
   ├─ lstat inventory (symlink confinement to /input, 4-tuple permissions, zip-slip guard)
   ├─ SHA-256 cached extraction + budgeted OCR (120s global cap) + strict PDF %%EOF & real XLSX <row r>
   ├─ Four-entity identity (document_id / file_id / content_id / alias_id) + partial-order admin DAG
   ├─ Multi-format admin & companion parsers (MD tables/lists, CSV/TSV, JSON, BibTeX, XLSX)
   └─ Emits /app/work/review_digest.md, review_queue.json, and atomic partial checkpoint result.json
   │
   ▼  Stage 3: Semantic Review -> /app/work/reviewed_decisions.json
   └─ Resolves conflicts/ambiguities/custom contract fields using actual source evidence (no placeholders)
   │
   ▼  Stage 4: /skills/weekly-skill/scripts/finalize_and_verify.py + replay_verify.py
   └─ Grounding-checks overrides -> rebuilds identity from scratch -> atomic staging swap to /app/output/library/
      -> dual-hashed .alias.json pointers -> rebuilds all manifests/CSVs/reports -> runs 8-gate audit
```

## Dependencies & Runtime Limits
- **Required**: Python 3.9+ standard library only (zero external hard dependencies).
- **Optional Container Accelerators** (auto-probed): `fitz` -> `pypdf`/`PyPDF2` -> `pdftotext` -> pure-Python PDF fallback; `pdftoppm + tesseract` (shared 120s global OCR budget); built-in pure-stdlib OOXML parser (real XLSX sheet names & `<row r>`).
- **Boundaries**: Cannot decrypt password-protected PDFs or bypass OS permission denials; never follows symlinks outside `/input`; never widens `0600` permissions; truncated files (`>80 pages` or `>5 MiB`) are flagged and excluded from content-equivalence deduplication; never invents publisher revisions from administrative notes.

## Self-Contained Verification (`eval_kit/`)
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```
Runs all 10 negative controls (`A01–A10`), 3-run deterministic reproducibility checks, and dynamically computed baseline-vs-skill ablation metrics against temporary synthetic fixtures.
