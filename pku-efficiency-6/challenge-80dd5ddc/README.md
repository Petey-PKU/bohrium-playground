# Research Knowledge Base Grounded QA (`challenge-80dd5ddc`)

A deterministic-first, version-aware Agent Skill for multi-file scientific knowledge base question answering with coordinate-preserving indexing, dual-pool hybrid retrieval, 1-to-1 claim-level evidence back-links, programmatic verbatim quote verification, and 5-tier honest uncertainty/abstention.

## Architecture
```text
/input (read-only research library + case.json + task.md)
   │
   ▼  [Stage 1: scripts/kb_index_and_retrieve.py — pure stdlib + dynamic tool probe]
   ├─ Read-only audit (permissions, symlinks, magic bytes, corrupt/empty/scanned files)
   ├─ Coordinate-preserving extractor (PDF page+para + OCR, MD/TXT/LaTeX section+para+lines, CSV/OOXML)
   ├─ Dual-layer dedup (SHA-256 + normalized text) + 4-signal Version Lineage DAG (admin notes first!)
   ├─ Offline hybrid retriever (bilingual EN/ZH BM25 + exact technical anchors + dual canonical/superseded pools)
   └─ Emits evidence_index.json, retrieval_trace.jsonl, early result.json, and /app/work/qa_dossier.md
   │
   ▼  [Stage 2: Agent Grounded Synthesis -> /app/work/grounded_answers.json]
   └─ Reads qa_dossier.md (and optional --query searches) to draft claim-level answers with verbatim quotes
   │
   ▼  [Stage 3: scripts/verify_and_finalize_qa.py + replay_qa.py]
   └─ Enriches SHA-256/version tags -> renders qa_report.md -> executes 8-gate source back-link audit
```

## Dependencies & Compatibility
- **Required**: Python 3.9+ standard library only (zero mandatory external packages, zero external API calls).
- **Optional Container Accelerators** (auto-probed at runtime):
  - PDF extraction: `fitz` (PyMuPDF) -> `pypdf`/`PyPDF2` -> `pdftotext` -> pure-Python fallback.
  - Scanned PDF OCR: `pdftoppm` + `tesseract` (`chi_sim+eng` / `eng`).
  - Office OOXML (`.docx`, `.xlsx`, `.pptx`): built-in pure-stdlib `zipfile` + `xml.etree.ElementTree` coordinate extractor.

## Quickstart
```bash
python3 scripts/kb_index_and_retrieve.py --input /input --work /app/work --output /app/output
# Draft /app/work/grounded_answers.json using /app/work/qa_dossier.md
python3 scripts/verify_and_finalize_qa.py --work /app/work --output /app/output
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /input
```

## Scope, Boundaries & Non-Goals
- **Best suited for**: Multi-document scientific repositories with version histories, renamed aliases, administrative version notes, mixed PDF/Office/Markdown/table formats, conflicting statements, and permission/readability hazards.
- **Explicit limits**:
  - Offline retrieval relies on lexical BM25 + bilingual n-grams + exact technical anchors (no external embedding API); agents can issue targeted `--query` reformulations for synonyms.
  - Cannot decrypt password-protected PDFs or bypass OS permission denials (`chmod 000`); dependent questions are explicitly marked `blocked_by_access_or_format` with recovery steps.
  - Scanned PDF pages without embedded text depend on container `pdftoppm` + `tesseract`; when unavailable, pages are flagged `ERR_SCANNED_NO_TEXT`.

## Repository Layout
- `SKILL.md` — Agent execution protocol & frontmatter
- `SUBMISSION.md` — Competition overview (好任务 / 好作品 / 好效果)
- `GITHUB_URL.txt` — Public GitHub repository link
- `scripts/kb_common.py` — Multi-format coordinate extractor, sniffing, bilingual tokenizer, contract/question parser
- `scripts/kb_index_and_retrieve.py` — Stage-1 library audit, version DAG, coordinate index, hybrid retriever & ad-hoc `--query`
- `scripts/verify_and_finalize_qa.py` — Stage-3 merger, citation enricher, Markdown report & 8-gate runner
- `scripts/replay_qa.py` — Independent third-party 8-gate citation & version-hygiene verifier
- `templates/` — `qa_answer_template.json`, `retrieval_config.json`
- `schemas/` — `qa_result_schema.json`
- `references/` — `citation_and_abstention_spec.md`, `exception_recovery_playbook.md`
- `examples/` — `minimal_example.md` (illustrative example)
