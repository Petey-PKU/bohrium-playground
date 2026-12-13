# Exception Handling & Human-Escalation Playbook

## 1. Input & Document Exceptions

| Error Code | Trigger Condition | Required Handling | Case Status Impact |
|---|---|---|---|
| `ERR_PERMISSION_DENIED` / `ERR_DIR_PERMISSION_DENIED` | Input file or directory unreadable (`chmod 000`) | Log path & OS error in `confirmation_and_escalation.json` and `uncertainty`; never guess contents | Set `status: "partial"` |
| `ERR_CORRUPT_OR_DISGUISED_PDF` / `ERR_DISGUISED_EXTENSION` | `.pdf` lacks `%PDF-` header or contains HTML | Log magic mismatch, refuse to trust extension, list recovery action | Set `status: "partial"` |
| `ERR_PDF_ENCRYPTED` / `ERR_PDF_TRUNCATED_OR_CORRUPT` | Password-locked or truncated PDF | Log error code, record affected plan/source as unverified | Set `status: "partial"` |
| `ERR_SCANNED_NO_TEXT` | PDF yields <20 extracted characters | Attempt OCR only if container `pdftoppm+tesseract` is available; otherwise mark unverified and escalate | Set `status: "partial"` |
| `WARN_EMPTY_FILE` / `ERR_INVALID_JSON` | Zero-byte file or malformed JSON contract | Record exact syntax error and line; do not invent missing contract values | Set `status: "partial"` |

## 2. Plan & Constraint Anomalies

1. **Missing Pages / Truncated Plan Sections**: Mark every affected domain `missing_prerequisite`, list exact missing sections in `missing_information`, and route affected items to `escalate_human_review`.
2. **Self-Contradicting Plan Numbers** (e.g., narrative states total cost ¥12,000 while line items sum to ¥15,400; or group count in Abstract differs from Methods): Record `PLAN_TOTAL_ARITHMETIC_MISMATCH` / `SAMPLE_ARITHMETIC_MISMATCH` / `INTERNAL_CONTRADICTION` as a hard blocker with both verbatim quotes and recomputed `Decimal` proof.
3. **Unknown Equipment Spec or Unlisted Instrument**: Classify strictly as `unverified_missing_spec` (never `available`). Require confirmation of model, calibration date, resolution, and booking slot before execution.
4. **Unconfirmed Ethics / Biosafety Approval**: Whenever human, animal, BSL-2/3, hazardous chemical, radiation/laser, or personal-data triggers appear without an explicit approval ID and compatible review lead time, add a mandatory pre-start gate to `conditions_for_proceeding` and `confirmation_and_escalation.json`.
5. **Multi-Version Regressions (`v1 -> v2 -> v3`)**: Never assume the newest version (`v3`) is automatically best. Compare every version independently; if `v3` fixed budget but introduced a booking overlap or out-of-domain parameter, flag `introduced_blockers` in `version_comparison.json` and recommend the genuinely lowest-risk version (or state that all versions require redesign).
6. **Overlong Documents / Budget Pressure**: Stage 1 always saves an honest early `/app/output/result.json` checkpoint in <1s. In Stage 2, inspect targeted sections cited in `/app/work/audit_dossier.md` rather than dumping full PDFs repeatedly, preserving model request budget for Stage 3 verification.
