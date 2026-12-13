# Directory, Metadata & Four-Signal Version Adjudication Specification

## 1. Six Mandatory Coverage Elements
Every library repair, ingestion, and archiving run MUST account for all six elements:
1. **File Types (`detected_kind` / `detected_mime`)**: Determined by magic bytes and structural inspection (PDF `%PDF-` + EOF check, OOXML zip XML inspection for DOCX/XLSX/PPTX, TAR/GZIP/ZIP, image headers, text encoding cascade). Extension mismatches are explicitly flagged.
2. **Metadata Fields**: Every populated field carries `{value, source_file, source_locator, method, confidence}`. Companion tables supplement missing fields; when companion labels contradict actual file content, actual content prevails and the conflict is logged.
3. **Directory Hierarchy**: Materialized non-destructively under `/app/output/library/` into `canonical/`, `versions_archive/`, `duplicates_aliases/`, `conflicts_review/`, `admin_notes/`, and `quarantine/`. Basename collisions use `__{sha256[:8]}` — never overwrite.
4. **Duplicate Files**:
   - **Layer 1 (Exact Byte Duplicates)**: Identical SHA-256 across any filename or folder -> canonical kept once; duplicates recorded as `.alias.json` pointers.
   - **Layer 2 (Content-Normalized Equivalent Aliases)**: Distinct bytes (e.g., PDF vs DOCX or whitespace tweak) with identical NFKC normalized text SHA-256 -> preserved in `versions_archive/` with explicit `content_alias_of` edge.
5. **Version Lineage (Four-Signal DAG)**:
   - **Priority 1 (`admin_version_note`)**: Authoritative administrative version notes, changelogs, errata, or repair memos (`X supersedes Y`, `Y is obsolete`).
   - **Priority 2 (`internal_doc_marker`)**: Explicit internal version numbers, revision dates, or draft/final markers read from actual file content.
   - **Priority 3 (`structural_diff`)**: Line/paragraph diff summaries (`difflib`) quantifying additions, deletions, and line similarity.
   - **Priority 4 (`filesystem_hint`)**: Filename version hints (`v2`, `final`) and filesystem `mtime` — lowest authority. Whenever Priority 4 contradicts Priority 1–2 (e.g., a file named `paper_final.pdf` that an admin note marks obsolete), `WARN_FILENAME_CONTRADICTS_CONTENT` is emitted.
   - **Fork Conflict**: Divergent edits with identical Priority 1–2 signals and no authoritative tie-breaker are placed in `conflicts_review/` with `version_status: "fork_conflict"` rather than arbitrarily choosing a winner.
6. **Permissions & Provenance**: POSIX `lstat` mode, readability, symlink targets, archive origin (`derived_from_archive`), pre-copy and post-copy SHA-256 checksums, retention policy, and replay verifier.

## 2. File Conservation Invariant
Every discovered non-control file MUST appear in exactly one terminal disposition bucket:
`ingested + deduplicated_alias + quarantined + skipped_with_reason == total_discovered`
Silent dropping is strictly prohibited and caught by Gate G2 (`replay_verify.py`).
