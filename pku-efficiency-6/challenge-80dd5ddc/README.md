# Research Knowledge Base Grounded QA (`challenge-80dd5ddc`)

A deterministic-first, version-aware Agent Skill (v2.0) for multi-file scientific knowledge base question answering with stable `evidence_id` programmatic citation assembly, alias-forwarding 5-pool hybrid retrieval, strict coordinate/version/numeric 8-gate verification, and 5-tier honest uncertainty/abstention.

## Architecture
```text
/input (read-only research library + case.json + task.md)
   │
   ▼  [Stage 1 & 2: scripts/kb_index_and_retrieve.py — pure stdlib + dynamic tool probe]
   ├─ Read-only audit: 4-tuple permissions (catches chmod 000 even under root), symlink
   │  confinement to /input, strict PDF %%EOF check, magic-byte sniffing, SHA-256 parse cache
   ├─ Coordinate-preserving extractor (raw_text + search_text dual representation):
   │  PDF page+para + 120s-capped OCR; MD/TXT/LaTeX section+para+exact lines;
   │  XLSX real sheet_name + XML <row r>; DOCX/PPTX/CSV/TSV/JSON/BibTeX
   ├─ Partial-order administrative version & alias DAG (MD/CSV/TSV/JSON/XLSX alias tables;
   │  zero forged total-order edges; canonical_file_id=null on obsolete/unresolved fork)
   ├─ Clean deduplicated BM25 + bilingual EN/ZH query bridge + alias forwarding across
   │  5 separate evidence pools (current / historical / conflicting / administrative / blocked)
   ├─ Emits evidence_index.json (E0001...), retrieval_trace.jsonl, early partial result.json,
   │  and /app/work/qa_dossier.md; supports on-demand --query & --read-doc helpers
   │
   ▼  [Stage 3: Agent Grounded Synthesis -> /app/work/grounded_answers.json]
   └─ Cites by stable evidence_id + quote_anchor (zero manual coordinate transcription)
   │
   ▼  [Stage 4: scripts/verify_and_finalize_qa.py + independent replay_qa.py]
   └─ Programmatically builds complete citations, rebuilds fresh result.json (zero stale
      contract fields), runs strict 8-gate verifier (type-specific coords, exact raw lines,
      version label, 5-tier status honesty, numeric/unit contradiction) BEFORE locking status
```

## Dependencies & Compatibility
- **Required**: Python 3.9+ standard library only (zero mandatory external packages, zero external API calls).
- **Optional Container Accelerators** (auto-probed at runtime):
  - PDF extraction: `fitz` (PyMuPDF) -> `pypdf`/`PyPDF2` -> `pdftotext` -> pure-Python fallback.
  - Scanned PDF OCR: `pdftoppm` + `tesseract` (`chi_sim+eng` / `eng`) under a bounded global `OCRBudget` (120s cap).
  - Office OOXML (`.docx`, `.xlsx`, `.pptx`): built-in pure-stdlib `zipfile` + `xml.etree.ElementTree` extractor reading real `<row r="...">` attributes and workbook sheet names.

## Quickstart
```bash
# Stage 2: Audit corpus, build evidence_id index & 5-pool retrieval dossier
python3 scripts/kb_index_and_retrieve.py --input /input --work /app/work --output /app/output

# Optional on-demand search / document inspection helpers
python3 scripts/kb_index_and_retrieve.py --output /app/output --query "annealing temperature"
python3 scripts/kb_index_and_retrieve.py --output /app/output --read-doc E0001

# Stage 3: Draft /app/work/grounded_answers.json citing evidence_id + quote_anchor
# Stage 4: Programmatically resolve citations, rebuild outputs & run strict 8-gate audit
python3 scripts/verify_and_finalize_qa.py --work /app/work --output /app/output

# Independent third-party replay verification against /input
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /input
```

## Self-Contained Verification Kit (`eval_kit/`)
Run the bundled offline synthetic benchmark (`B01–B10` negative controls, all 5 support statuses, 3-run determinism, and dynamically computed baseline vs. Skill v2.0 ablation):
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```

## Scope, Boundaries & Non-Goals
- **Best suited for**: Multi-document scientific repositories with version histories, renamed or cross-lingual aliases, administrative version notes, mixed PDF/Office/Markdown/table formats, conflicting statements, and permission/readability hazards.
- **Explicit limits**:
  - Offline retrieval relies on clean deduplicated lexical BM25 + bilingual n-grams + exact technical anchors + alias forwarding (no external embedding API); agents should use `--query` and `--read-doc` for domain paraphrases not covered by the initial query.
  - Cannot decrypt password-protected PDFs or bypass OS permission denials (`chmod 000`) or out-of-scope symlinks; dependent questions are explicitly marked `blocked_by_access_or_format` with recovery steps.
  - Scanned PDF pages without embedded text depend on container `pdftoppm` + `tesseract` within the 120s OCR budget; when unavailable or exhausted, pages are explicitly flagged `ERR_SCANNED_NO_TEXT` / `ERR_OCR_BUDGET_EXCEEDED`.
  - Gate G7 numeric/unit consistency checks direct same-unit magnitude discrepancies (skipping claims that document an explicit `unit_conversion_note`); deeper domain-specific derivations still require agent review.

## Repository Layout
- `SKILL.md` — Agent 4-stage execution protocol & frontmatter
- `SUBMISSION.md` — Competition overview (好任务 / 好作品 / 好效果)
- `GITHUB_URL.txt` — Public GitHub repository link
- `scripts/kb_common.py` — Multi-format coordinate extractor (`raw_text`/`search_text`), strict PDF `%%EOF`, real XLSX `<row r>`, `OCRBudget`, scientific quantity extractor, unified collision-free question parser
- `scripts/kb_index_and_retrieve.py` — Stage-2 audit, 4-tuple permissions, symlink confinement, partial-order version/alias DAG, clean deduplicated 5-pool retriever, `--query` & `--read-doc`
- `scripts/verify_and_finalize_qa.py` — Stage-4 `evidence_id` citation builder, fresh `result.json` rebuild, report renderer & post-verification status lock
- `scripts/replay_qa.py` — Independent third-party 8-gate citation, coordinate, version & numeric verifier
- `templates/` — `qa_answer_template.json`, `retrieval_config.json` (runtime-wired weights & limits)
- `schemas/` — `qa_result_schema.json`
- `references/` — `citation_and_abstention_spec.md`, `exception_recovery_playbook.md`
- `examples/` — `minimal_example.md` (illustrative example)
- `eval_kit/` — Self-contained synthetic fixture generator, expected invariants, scoring guide & automated evaluator (`B01–B10`)
