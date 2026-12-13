# Statistical Verification Methodology & 8-Gate Rubric

## 1. Exact Pure-Python Statistical Recomputation (`scripts/stat_math.py`)

All tail probabilities are computed analytically in pure Python (Lentz continued-fraction regularized incomplete beta $I_x(a, b)$ and upper regularized incomplete gamma $Q(a, x)$) without external dependency fragility:
- **Normal `z`**: $p_{2} = \operatorname{erfc}(|z| / \sqrt{2})$
- **Student's `t(df)`**: $p_{2} = I_{\text{df}/(\text{df}+t^2)}(\text{df}/2,\; 1/2)$
- **Fisher's `F(df1, df2)`**: $p = I_{\text{df}_2/(\text{df}_2 + \text{df}_1 F)}(\text{df}_2/2,\; \text{df}_1/2)$
- **Chi-square `chi2(df)`**: $p = Q(\text{df}/2,\; \chi^2/2)$
- **Pearson `r(df)`**: $t = r\sqrt{\text{df}/(1-r^2)}$ evaluated via Student's `t(df)`

### Rounding-Envelope Discipline
Before flagging a `statcheck` discrepancy, the engine computes the full p-value interval across `[|stat| - 0.5*ULP, |stat| + 0.5*ULP]` and compares against `[p_reported - 0.5*ULP, p_reported + 0.5*ULP]`. It also checks whether a one-tailed test explains the reported `p` (classifying that as a `minor` `reporting_norm_gap` rather than a `critical` error).

## 2. Eight Mandatory Verification Gates (`G1`–`G8`)

| Gate | Name | Enforcement Rule |
|---|---|---|
| `G1` | `artifacts_complete` | All expected files exist and are non-empty under `/app/output/` |
| `G2` | `five_facet_and_six_dim_coverage` | All 5 core facets and 6 review-dimension mappings present |
| `G3` | `verbatim_evidence_backlink` | Every `confirmed_numeric_or_method_error` carries a grounded quote; every cited `verbatim_quote` matches `/input` on disk |
| `G4` | `type_and_severity_calibration` | `verified_consistent` / `needs_human_verification` must have `severity: "none"`; `advisory_suggestion` cannot be `critical`/`major`; `unreported_or_missing_evidence` cannot be auto-inflated to `critical`; actionable `revision_suggestion` required |
| `G5` | `statistical_recomputation_integrity` | Re-verifies every `statcheck` and `k/N` percentage entry deterministically |
| `G6` | `honest_status_and_exceptions` | Forbids `status: "completed"` if any unreadable/corrupt/scanned file exists |
| `G7` | `scope_and_boundary_honesty` | Verifies explicit `scope_and_boundary_notice` |
| `G8` | `output_contract_compliance` | Verifies `case_id`, core fields, and all dynamic `/input/case.json` `output_contract` fields |
