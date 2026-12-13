# QA Exception, Access-Block & Conflict Recovery Playbook

| Error / Condition | Detection Mechanism | Required QA Behavior |
|---|---|---|
| `ERR_PERMISSION_DENIED` | `PermissionError` on directory list or file open | Log in `exceptions_and_recovery.json`. If a question targets this file, set `support_status: "blocked_by_access_or_format"`, list `blocked_files`, and recommend `chmod u+r` / access grant. Never guess contents. |
| `ERR_SCANNED_NO_TEXT` | PDF page has `<30` extractable chars and OCR unavailable/blank | Auto-run `pdftoppm + tesseract` when available; if still unreadable, flag `ERR_SCANNED_NO_TEXT` and mark dependent questions `blocked_by_access_or_format` or `partially_supported`. |
| `ERR_CORRUPT_FILE` / `ERR_PDF_ENCRYPTED` | Truncated PDF (`%%EOF` missing), `/Encrypt` marker, invalid ZIP/OOXML, extension mismatch | Log explicitly with exact path; exclude from clean citation pool and warn if a question targets that document. |
| `ERR_EMPTY_DIR` / Empty Corpus | Zero files or zero extractable chunks | Do NOT fabricate answers; mark questions `insufficient_or_absent` with `searched_scope` and corpus emptiness report. |
| `WARN_FILENAME_CONTRADICTS_CONTENT` | File named `final` loses to newer internal version or admin note | Follow admin note & internal content; explain filename trap in `version_notes`. |
| `fork_conflict` / Contradictory Sources | Divergent edits or opposing claims across sources | Set `support_status: "conflicting_evidence"`, quote both sides verbatim with coordinates, and state whether any admin note resolves the conflict. |
| Gate G4 Failure (`QUOTE_NOT_FOUND` / `COORD_MISMATCH`) | Verbatim quote missing or on wrong page/line | Re-open source file at true coordinate, copy exact substring, update `grounded_answers.json`, and re-run Stage 3 until 8/8 PASS. |
