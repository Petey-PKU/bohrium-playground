# Exception & Recovery Playbook (11-Class Taxonomy)

| Error Code | Trigger Condition | Disposition | Required Recovery Action |
|---|---|---|---|
| `ERR_PERMISSION_DENIED` | `PermissionError` on `listdir` or file read (`chmod 000`) | `skipped_with_reason` (never silent) | Grant `chmod u+rx` (dir) / `chmod u+r` (file) on source path and re-run. |
| `ERR_BROKEN_SYMLINK` | Symlink target does not exist | `skipped_with_reason` | Restore missing target path or repair symlink before re-ingesting. |
| `ERR_CYCLIC_SYMLINK` | Symlink loop detected via resolved realpath set | Traversal halted on cycle | Remove cyclic symlink and re-run ingestion. |
| `ERR_CORRUPT_FILE` | Truncated PDF (missing `%%EOF`), corrupt ZIP/OOXML, unreadable container | `quarantined` + `.quarantine.json` | Retrieve intact source copy and validate SHA-256 before promoting to `canonical/`. |
| `ERR_EXTENSION_MISMATCH` | Magic bytes disagree with filename suffix (e.g., HTML saved as `.pdf`) | `quarantined` (if corrupt) or flagged warning | Inspect provenance; do not treat mislabeled file as valid target format. |
| `ERR_EMPTY_FILE` | Zero-byte regular file | `quarantined` + `.quarantine.json` | Confirm whether transfer/export was interrupted; replace from source if needed. |
| `ERR_SCANNED_NO_TEXT` | PDF page has `<30` extractable chars and OCR unavailable or blank | `ingested` + explicit `uncertainty` | Run OCR (`pdftoppm` + `tesseract` with matching language pack) on listed pages. |
| `ERR_ARCHIVE_UNSAFE` | Archive member contains `..`, absolute path, symlink, or exceeds size cap | Member blocked; safe members extracted | Inspect archive provenance; sanitize unsafe entries externally if required. |
| `ERR_NAME_COLLISION` | Two distinct files normalize to identical target path | Both preserved via `__{sha256[:8]}` suffix | Review family assignment; zero bytes overwritten. |
| `ERR_HASH_MISMATCH` | Post-copy SHA-256 != pre-copy SHA-256 | Flagged `critical`; Gate G3 fails | Re-copy file, check filesystem health/quota, and re-verify `SHA256SUMS.txt`. |
| `ERR_DISK_SPACE` / `ERR_EMPTY_DIR` | `ENOSPC` on write / empty input subdirectory | Logged explicitly with path & remediation | Free disk space and retry / confirm empty dir intent in manifest. |

## Honest Status Rule
- Set `result.json["status"] = "completed"` ONLY when zero unresolved `error`/`critical` exceptions and zero unresolved `fork_conflict` families exist and all `output_contract` fields are populated.
- Otherwise set `result.json["status"] = "partial"` and list every limitation in `uncertainty` and `exceptions_and_recovery.json`.
