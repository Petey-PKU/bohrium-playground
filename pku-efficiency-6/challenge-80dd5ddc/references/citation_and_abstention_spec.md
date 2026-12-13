# Citation Coordinate Grammar, Version Hygiene & 5-Tier Uncertainty Specification

## 1. Coordinate-Preserving Citation Standard
Every factual claim in an answer MUST link 1-to-1 to at least one verifiable citation object containing:
- `file_path`: Relative path inside `/input` matching `corpus_inventory.json`.
- `sha256_prefix`: 12-character SHA-256 prefix auto-enriched and cross-checked against raw bytes.
- `version_label` & `version_status`: Authoritative status from four-signal lineage (`canonical_current`, `superseded`, `draft_or_preprint`, `fork_conflict`, `content_equivalent_alias`).
- Exact structural coordinate by file type:
  - **PDF**: `page` (1-based) + `paragraph_index` (1-based) + `ocr_derived` flag.
  - **Markdown / TXT / LaTeX / JSON / BibTeX**: `section` + `paragraph_index` + `line_range` (`Lstart-Lend`).
  - **CSV / TSV / XLSX**: `section` (sheet/table) + `locator` (`row:N` or `sheet:S, row:N`).
  - **DOCX / PPTX**: `paragraph:N` / `slide:N`.
- `verbatim_quote`: Exact substring copied from that coordinate (programmatically checked by Gate G4!).

## 2. Version Hygiene Rules
- Priority order for determining authoritative version: `P1 Admin Version Notes > P2 Internal Document Markers > P3 Structural Diff > P4 Filename/mtime`.
- **Never cite a `superseded` or `draft_or_preprint` file as `primary_evidence` without checking the canonical version.**
- When a question concerns a parameter that changed across versions:
  1. State the canonical current value as `primary_evidence`.
  2. Optionally cite the superseded document with `citation_role: "historical_comparison"` and explain the supersession in `version_notes`.
- When two unranked fork-conflict documents disagree with no authoritative tie-breaker, set `support_status: "conflicting_evidence"` and cite both sides (`conflict_side_a` and `conflict_side_b`).

## 3. Five-Tier Uncertainty & Honest Abstention Taxonomy
| `support_status` | When to Use | Mandatory Disclosure |
|---|---|---|
| `supported` | Direct verbatim evidence from `canonical_current` covers all parts of the question. | 1-to-1 claim citations verified by Gate G4. |
| `partially_supported` | Part of the question is backed by canonical evidence, but sub-questions/parameters are missing. | Verified citations for backed claims + exact `missing_evidence` for uncovered parts. |
| `conflicting_evidence` | Two authoritative sources or unranked versions contradict each other. | Verbatim quotes from BOTH sides + explanation of conflict/tie-breaker status. |
| `insufficient_or_absent` | Knowledge base contains NO direct evidence supporting an answer. | Explicit abstention ("知识库中无直接依据") + exact `missing_evidence` + `searched_scope`. |
| `blocked_by_access_or_format` | A relevant file exists by path/title/metadata, but is unreadable (`chmod 000`), corrupt, encrypted, or scanned without OCR text. | Exact `blocked_files` + error code + concrete `recovery_action`. |
