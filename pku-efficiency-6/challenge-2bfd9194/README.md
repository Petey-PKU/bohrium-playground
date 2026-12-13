# Research Library Steward (`challenge-2bfd9194`)

A production-grade, deterministic-first Agent Skill for scientific file ingestion, directory organization, provenance-tagged metadata cataloging, content-based deduplication, four-signal version management, and verifiable long-term archiving.

## Architecture
```text
/input (read-only)
   │
   ▼  [Stage 1: scripts/steward_engine.py — pure Python stdlib + dynamic container tool probe]
   ├─ Read-only lstat inventory (permissions, symlinks, empty dirs, zip-slip archive guard)
   ├─ Magic-byte sniffing + multi-format extraction (PDF/OCR/OOXML/MD/CSV/JSON/BibTeX/LaTeX)
   ├─ Provenance-tagged metadata + companion table cross-check (content prevails over wrong labels)
   ├─ Dual-layer content dedup (SHA-256 exact + normalized-text alias) + 4-signal version DAG
   └─ Non-destructive /app/output/library/ materialization + post-copy SHA-256 + early result.json
   │
   ▼  [Stage 2: Agent Semantic Review via /app/work/llm_review_digest.md]
   └─ Reads administrative version notes, adjudicates nuanced conflicts/aliases -> /app/work/llm_overrides.json
   │
   ▼  [Stage 3: scripts/finalize_and_verify.py + replay_verify.py]
   └─ Merges verified overrides -> finalizes contract-complete result.json -> runs 8-gate audit
```

## Dependencies & Compatibility
- **Required**: Python 3.9+ standard library only (zero mandatory third-party packages).
- **Optional Container Accelerators** (auto-detected at runtime via `detect_available_tools()`):
  - PDF text/meta: `fitz` (PyMuPDF) -> `pypdf`/`PyPDF2` -> `pdftotext` + `pdfinfo` -> pure-Python PDF fallback.
  - Scanned PDF OCR: `pdftoppm` + `tesseract` (`chi_sim+eng` or `eng`).
  - Office OOXML (`.docx`, `.xlsx`, `.pptx`): built-in pure-stdlib `zipfile` + `xml.etree.ElementTree` extractor (no external packages needed).

## Quickstart
```bash
python3 scripts/steward_engine.py --input /input --work /app/work --output /app/output
python3 scripts/finalize_and_verify.py --work /app/work --output /app/output
python3 /app/output/replay_verify.py --output-dir /app/output
```

## Scope, Boundaries & Non-Goals
- **Best suited for**: Research project handovers, document library repairs, mixed-format corpora with aliases, duplicates, administrative version notes, companion tables, and permission/corruption hazards.
- **Explicit limits**:
  - Password-encrypted PDFs (`ERR_PDF_ENCRYPTED`) and unreadable permissions (`ERR_PERMISSION_DENIED`) cannot be decrypted or bypassed; they are logged honestly with concrete recovery instructions.
  - Scanned PDFs without text layers require `pdftoppm` + `tesseract` for OCR; when absent, affected pages are flagged as `ERR_SCANNED_NO_TEXT`.
  - Archive expansion is bounded to 1 level and 100 MB decompressed payload to prevent zip-bombs; path traversal (`..`, absolute paths, symlink members) is always blocked.
  - Never mutates `/input`, never connects to external private Zotero/cloud accounts, and never invents missing metadata or hidden test outputs.

## Repository Layout
- `SKILL.md` — Agent execution protocol & frontmatter
- `SUBMISSION.md` — Competition overview (好任务 / 好作品 / 好效果)
- `GITHUB_URL.txt` — Public GitHub repository link
- `scripts/lib_common.py` — Sniffing, extraction, hashing, archive guard, and contract parsing
- `scripts/steward_engine.py` — Stage-1 ingestion, dedup, lineage DAG & materialization engine
- `scripts/finalize_and_verify.py` — Stage-3 override merger, handover report & 8-gate audit
- `scripts/replay_verify.py` — Independent third-party replay & checksum verifier
- `templates/` — `directory_template.yaml`, `metadata_mapping.json`
- `schemas/` — `result_schema.json`
- `references/` — `directory_and_version_spec.md`, `exception_recovery_playbook.md`
- `examples/` — `minimal_example.md` (illustrative example)
