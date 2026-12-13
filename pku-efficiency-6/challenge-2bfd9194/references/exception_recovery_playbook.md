# Exception & Recovery Playbook (v2.0 Taxonomy)

| Error Code | Trigger Condition | Disposition | Required Recovery Action |
|---|---|---|---|
| `ERR_PERMISSION_DENIED` | 4-tuple POSIX mode check (`(mode & 0o444) == 0`, catches `chmod 000` even under root) or `PermissionError` on `listdir`/read | `skipped_with_reason` (never silent; never widens `0600` on copy) | Grant `chmod u+rx` (dir) / `chmod u+r` (file) on source path and re-run. |
| `ERR_SYMLINK_OUTSIDE_SCOPE` | Symlink target resolves outside authorized `/input` root | `skipped_with_reason` (never followed) | Copy authorized file inside `/input` instead of linking externally. |
| `ERR_BROKEN_SYMLINK` | Symlink target does not exist | `skipped_with_reason` | Restore missing target path or repair symlink before re-ingesting. |
| `ERR_CYCLIC_SYMLINK` | Symlink loop detected via resolved realpath set | Traversal halted on cycle | Remove cyclic symlink and re-run ingestion. |
| `ERR_CORRUPT_FILE` | Strict PDF trailer `%%EOF` missing (even if `endobj` present), corrupt ZIP/OOXML, unreadable container | `quarantined` + `.quarantine.json` | Retrieve intact source copy and validate SHA-256 before promoting to `canonical/`. |
| `ERR_EXTENSION_MISMATCH` | Magic bytes disagree with filename suffix (e.g., HTML saved as `.pdf`) | `quarantined` (if corrupt) or flagged warning | Inspect provenance; do not treat mislabeled file as valid target format. |
| `ERR_EMPTY_FILE` | Zero-byte regular file | `quarantined` + `.quarantine.json` | Confirm whether transfer/export was interrupted; replace from source if needed. |
| `ERR_SCANNED_NO_TEXT` / `ERR_OCR_BUDGET_EXCEEDED` | PDF page has `<25` extractable chars and OCR unavailable, blank, or 120s global `OCRBudget` exhausted | `ingested` + explicit `uncertainty` | Run OCR (`pdftoppm` + `tesseract` with matching language pack) on listed pages. |
| `ERR_ARCHIVE_UNSAFE` | Archive member contains `..`, absolute path, symlink, or exceeds size cap | Member blocked; safe members extracted | Inspect archive provenance; sanitize unsafe entries externally if required. |
| `ERR_AMBIGUOUS_BASENAME_REF` | Administrative note references a bare basename matching multiple distinct files in `/input` | Logged `error` (downgraded to `info/resolved` once adjudicated via `file_id` or `resolved_ambiguities`) | Disambiguate target file in `/app/work/reviewed_decisions.json` using relative paths or `file_id`. |
| `ERR_UNGROUNDED_METADATA_OVERRIDE` | Proposed Stage-2 metadata override cannot be grounded in file text, path, or companion table | Override rejected cleanly | Verify value against raw source text before overriding metadata. |
| `ERR_NAME_COLLISION` | Two distinct files normalize to identical target path | Both preserved via `__{sha256[:8]}` suffix | Review document group assignment; zero bytes overwritten. |
| `ERR_HASH_MISMATCH` | Post-copy SHA-256 != pre-copy SHA-256 or alias pointer payload hash mismatch | Flagged `critical`; Gate G3 fails | Re-copy file, check filesystem health/quota, and re-verify `SHA256SUMS.txt`. |
| `ERR_DISK_SPACE` / `ERR_EMPTY_DIR` / `ERR_EMPTY_INPUT_CORPUS` | `ENOSPC` on write / empty subdirectory / zero discoverable corpus files | Logged explicitly with path & remediation | Free disk space and retry / confirm empty mount or directory intent. |

## Honest Status Rule
- Set `result.json["status"] = "completed"` ONLY when all 8 verification gates pass (`overall_pass = true`), zero unresolved `error`/`critical` exceptions exist, zero unresolved `fork_conflict` documents exist, and all `output_contract` fields and workorder requirements are populated without placeholders.
- Otherwise `finalize_and_verify.py` enforces `result.json["status"] = "partial"` AFTER running the 8-gate audit and lists every limitation in `uncertainty` and `exceptions_and_recovery.json`.
