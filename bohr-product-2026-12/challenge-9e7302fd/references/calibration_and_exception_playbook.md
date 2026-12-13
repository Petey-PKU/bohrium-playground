# Severity Calibration & Exception Handling Playbook

## 1. Avoiding Common Peer-Review Failure Modes

1. **Unreported != Wrong**: If power analysis, randomization sequence generation, or missing-data handling is absent from the manuscript, classify strictly as `unreported_or_missing_evidence` (`major` or `minor`), NOT `confirmed_numeric_or_method_error`.
2. **Respect Clean Papers**: Never force defect verdicts on sound statistical work. Explicitly log verified `statcheck`, CI, percentage, and design checks as `verified_consistent` (`severity: "none"`).
3. **Check Non-Standard Methods Before Flagging**: Asymmetric CIs can legitimately arise from bootstrap, profile-likelihood, or exact binomial methods; the engine classifies moderate asymmetry as `needs_human_verification` rather than a hard error.
4. **GRIM Boundary Guard**: Only apply GRIM when measurements are integer-valued scales with no item-level missingness and $N < 10^{\text{decimals}}$.

## 2. Input & Document Exceptions

- **Scanned PDF / Unreadable Tables (`ERR_SCANNED_NO_TEXT`)**: Record the affected file/page in `uncertainty`, mark affected checks as `needs_human_verification` (`severity: "none"`), and hold `status: "partial"`.
- **Missing Supplementary Material / Figures**: State explicitly which table or appendix was absent from `/input`; never infer missing numbers.
- **Disguised or Corrupt Files (`ERR_DISGUISED_EXTENSION`, `ERR_PDF_TRUNCATED_OR_CORRUPT`)**: Log error code and recovery action; hold `status: "partial"`.
- **Multilingual / Mixed Terminology**: Preserve verbatim source quotes in original language without altering numbers or units.
