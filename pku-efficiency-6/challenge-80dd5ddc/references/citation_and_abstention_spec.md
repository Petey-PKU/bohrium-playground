# Citation Coordinate Grammar, Version Hygiene & 5-Tier Uncertainty Specification (v2.0)

## 1. Programmatic `evidence_id` Citation Architecture
To eliminate manual coordinate transcription errors and stale version labels, agents draft answers in `/app/work/grounded_answers.json` by citing stable evidence unit IDs emitted in `evidence_index.json` and `qa_dossier.md`:

```json
{
  "evidence_id": "E0012",
  "citation_role": "primary_evidence",
  "quote_anchor": "short unique verbatim substring from raw_text"
}
```

During Stage 4 (`scripts/verify_and_finalize_qa.py`), the resolver programmatically populates every authoritative field from `evidence_index.json` + `corpus_inventory.json`:
- `file_path`: Relative path inside `/input`.
- `sha256_prefix`: 12-character SHA-256 prefix verified against raw disk bytes.
- `version_label` & `version_status`: Authoritative status from partial-order lineage (`canonical_current`, `superseded`, `draft_or_preprint`, `obsolete_no_replacement`, `fork_conflict`, `exact_duplicate_alias`).
- **Mandatory type-specific coordinates (strictly enforced by Gate G4)**:
  - **PDF**: `page` (1-based, required) + `paragraph_index` (1-based, required) + `ocr_derived` flag.
  - **Markdown / TXT / LaTeX / JSON / BibTeX / CSV / TSV**: `section` + `paragraph_index` + exact raw `line_range` (`Lstart-Lend`, required; Gate G4 slices exact raw lines with ZERO ±1 slack!).
  - **XLSX**: `sheet_name` (workbook sheet name, required) + `row_number` (true XML `<row r="N">` attribute, required, never sequential non-empty counter!).
  - **DOCX / PPTX**: `paragraph_index` / `slide` + `locator`.
- `verbatim_quote`: Exact substring resolved from immutable `raw_text` (never from normalized `search_text`).
- Explicit legacy `citations[]` are still accepted for backward compatibility, but Gate G4 strictly checks every declared coordinate and `version_label` without silently overwriting wrong labels.

## 2. Version Hygiene & Partial-Order Rules (Gate G5)
- Authority priority: `P1 Administrative Version Notes & Alias Tables (MD/CSV/TSV/JSON/XLSX) > P2 Internal Document Markers > P3 Structural Diff > P4 Filename/mtime`.
- **No forged total order**: When two files lack a valid supersession/lineage edge, no fake `A -> B` ordering is invented. Unresolved forks (`fork_conflict`) and obsolete singletons (`obsolete_no_replacement`) set `canonical_file_id = null`.
- **Citation role policy**:
  - `primary_evidence`: Permitted ONLY for `canonical_current` (or explicitly reconciled current records). Never use for `superseded`, `draft_or_preprint`, or `obsolete_no_replacement`.
  - `historical_comparison`: Permitted when contrasting an older superseded/draft document alongside the current canonical citation.
  - `historical_target`: Permitted when the question explicitly asks about a historical version (e.g., *"What value was used in v1.0?"*).
  - `conflict_side_a` / `conflict_side_b`: Required when two authoritative or unranked fork sources disagree (`support_status: "conflicting_evidence"`).

## 3. Five-Tier Uncertainty & Honest Abstention Taxonomy (Gate G6)
| `support_status` | When to Use | Mandatory Verified Requirements |
|---|---|---|
| `supported` | Direct verbatim evidence from `canonical_current` (or `historical_target` for explicit historical questions) covers all parts of the question. | ≥1 atomic claim in `claims[]`, 1-to-1 Gate-G4-verified citations, zero Gate-G7 numeric/unit contradictions. |
| `partially_supported` | Part of the question is backed by verified evidence, while other sub-questions or parameters are missing. | **BOTH** ≥1 Gate-G4-verified citation for supported claims **AND** non-empty `uncertainty_and_gaps.missing_evidence` for the uncovered portion. |
| `conflicting_evidence` | Two authoritative sources or unranked fork versions contradict each other with no authoritative tie-breaker. | **≥2 DISTINCT** Gate-G4-verified evidence citations (duplicating the same file/locator/quote fails Gate G6!) plus conflict explanation. |
| `insufficient_or_absent` | Knowledge base contains NO direct evidence supporting an answer. | Explicit abstention + non-empty `uncertainty_and_gaps.missing_evidence` + non-empty `uncertainty_and_gaps.searched_scope`. |
| `blocked_by_access_or_format` | A relevant file exists by path/title/metadata, but is unreadable (`chmod 000`), symlink-blocked, corrupt, encrypted, or scanned without OCR text. | Non-empty `uncertainty_and_gaps.blocked_files` (must correspond to genuinely unreadable/unindexed files) + concrete `recovery_action`. |

## 4. Scientific Numeric & Unit Consistency (Gate G7)
- Gate G7 extracts scientific numbers paired with units (e.g., `740 °C`, `12.5 mg/mL`, `98.2%`, `5.0 bar`, `1.2e-3 mol/L`) from each `claim_text` and its linked `verbatim_quote`s.
- If a claim states a different value for the same unit than every linked quote, Gate G7 fails unless the claim documents an explicit `unit_conversion_note`.
- Whenever any gate (`G1–G8`) fails or any corpus/answer blocker is present, Stage 4 enforces `result.json["status"] = "partial"` (never `"completed"`).
