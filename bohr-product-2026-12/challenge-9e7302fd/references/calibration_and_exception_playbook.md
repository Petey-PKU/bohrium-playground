# Calibration & Exception Handling Playbook (v3.0)

## 1. Five-Question Discipline & Anti-False-Positive Rules

Every formal finding written into `result.json` should answer:
1. **Exact Location**: Which file, section, page/line/table row, and verbatim quote?
2. **Author Claim**: What exact design, statistical, or numerical claim do the authors make?
3. **Grounded Basis**: Why does deterministic recomputation, source data, or methodological structure support or contradict it?
4. **Conclusion Impact**: Does it invalidate/reverse a primary conclusion (`critical`), affect reproducibility/inference (`major`), reflect a precision/formatting gap (`minor`), or serve as an optional check (`advisory`)?
5. **Minimal Revision**: What concrete, minimal action should the authors take?

### Guardrails Against Common Peer-Review Errors
1. **Unreported != Wrong**: Missing power calculation, randomization sequence generation, blinding details, or missing-data handling must be classified as `unreported_or_missing_evidence` (`major` or `minor`), NEVER `confirmed_numeric_or_method_error`.
2. **Respect Clean Manuscripts**: Never force defect verdicts on sound work. Keep routine passing checks in `statistical_verification_ledger.json`, and explicitly record key primary checks as `verified_consistent` (`severity: "none"`).
3. **Check Sidedness & Rounding Envelopes**: Integer-rounded statistics (e.g., `z = 2`) span `[1.5, 2.5]`; one-tailed matches without stated sidedness are `reporting_norm_gap` (`minor`), not `critical` contradictions.
4. **Verify CI-to-p Attribution**: Never flag a main-effect 95% CI against an adjacent interaction, trend, heterogeneity, or omnibus p-value.
5. **Non-Additive Table Rows**: Never sum means, medians, SDs, rates, ratios, or pooled averages against a `Total`/`Overall` row.
6. **GRIM Boundary Guard**: Only apply GRIM when measurements are integer-valued scales with no item-level missingness and $N < 10^{\text{decimals}}$.

## 2. Input & Document Exceptions

- **Scanned PDF / Blank Pages (`ERR_SCANNED_NO_TEXT`)**: Detected strictly from real non-whitespace characters (excluding synthetic page headers). Record in `uncertainty`, mark affected checks `needs_human_verification` (`severity: "none"`), and hold `status: "partial"`.
- **Missing Supplementary Tables / Figures**: Explicitly state which artifact was absent from `/input`; never infer missing numbers.
- **Disguised or Corrupt Files (`ERR_DISGUISED_EXTENSION`, `ERR_PDF_TRUNCATED_OR_CORRUPT`, `ERR_INVALID_JSON`)**: Log exact error code and recovery step; hold `status: "partial"`.
- **Signed Numbers Across PDF Line Breaks**: Preserve unary minus signs verbatim (e.g. `effect = -0.27`); never match positive numbers against negative source text.
