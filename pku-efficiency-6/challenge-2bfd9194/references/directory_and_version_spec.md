# Directory, Four-Entity Identity & Partial-Order Version Specification (v2.0)

## 1. Four-Entity Identity Model
To avoid conflating physical copies, aliases, administrative updates, and scientific revisions, every library is modeled using four distinct entities:
1. **`document_id` (`DOC-xxx`)**: Logical scientific document or record.
2. **`file_id` (`Fxxxx`)**: Physical file artifact discovered under `/input`.
3. **`content_id` (`sha256[:16]`)**: Exact raw byte identity.
4. **`alias_id` (`ALS-xxx`)**: Registered alias, historical path, or duplicate filename mapped to a logical document.

## 2. Explicit Relation Taxonomy (No Invented Publisher Revisions)
- `exact_duplicate_of`: Byte-identical SHA-256 copy -> stored once; duplicates replaced by dual-hashed `.alias.json` pointers (`pointer_sha256` + `resolved_payload_sha256`).
- `alternate_representation_of`: Distinct bytes with identical scientific-symbol-preserving NFKC text hash (preserves `+`, `-`, `<`, `>`, `=`, `%`, `±`; truncated extractions `>80 pages` or `>5 MiB` are NEVER eligible).
- `alias_of`: Administrative alias mapping recorded in Markdown tables, CSV/TSV, JSON, XLSX, or version notes.
- `administratively_supersedes`: Explicit P1 administrative directive (preserves true partial order — if `A -> C` and `B -> C`, `A` and `B` are NOT forced into a linear edge `A -> B`).
- `content_revision_of`: Internal P2 version/date progression supported by diff summary.
- `conflicts_with`: Undominated fork branches with no authoritative tie-breaker -> `canonical_file_id = null`.
- `obsolete_no_replacement`: Single document explicitly marked obsolete/retracted with no superseding record -> `canonical_file_id = null`.

## 3. Metadata Grounding & Conflict Policy
- Actual file contents & primary embedded properties (`/Author`, NOT PDF `/Creator`) prevail over erroneous companion labels; conflicts are logged explicitly.
- DOIs are extracted only from the document header region (before References/Bibliography) to avoid capturing cited papers' DOIs.
- Document content dates (`document_date`) and embedded file timestamps (`embedded_file_date`) are tracked separately.
- Stage-3 metadata overrides MUST be grounded in source text (`evidence_quote` or value verified in source) with an explicit `source_locator`; ungrounded overrides are rejected with `ERR_UNGROUNDED_METADATA_OVERRIDE`.

## 4. Independent Conservation & Dual-Hash Invariants
- `ingested + deduplicated_alias + quarantined + skipped_with_reason == total_discovered` verified by independently rescanning `/input`.
- Every materialized file matches `SHA256SUMS.txt` and `source_sha256`; every `.alias.json` pointer matches `pointer_sha256` AND its resolved payload file matches `resolved_payload_sha256 == source_sha256`.
