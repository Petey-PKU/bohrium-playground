# Statistical Verification Methodology & Read-Only 4-Check Verifier (v3.0)

## 1. Full-Precision Pure-Python Statistical Engine (`scripts/stat_math.py`)

All tail probabilities are computed analytically in pure Python (Lentz continued-fraction regularized incomplete beta $I_x(a, b)$ and upper regularized incomplete gamma $Q(a, x)$) without external dependency fragility:
- **Normal `z`**: $p_{2} = \operatorname{erfc}(|z| / \sqrt{2})$
- **Student's `t(df)`**: $p_{2} = I_{\text{df}/(\text{df}+t^2)}(\text{df}/2,\; 1/2)$
- **Fisher's `F(df1, df2)`**: $p = I_{\text{df}_2/(\text{df}_2 + \text{df}_1 F)}(\text{df}_2/2,\; \text{df}_1/2)$
- **Chi-square `chi2(df)`**: $p = Q(\text{df}/2,\; \chi^2/2)$
- **Pearson `r(df)`**: $t = r\sqrt{\text{df}/(1-r^2)}$ evaluated via Student's `t(df)`
- **Scale-Invariant Two-Sample Student & Welch `t`**: Normalizes `(m1, m2, sd1, sd2)` by `max(|m1|, |m2|, sd1, sd2)` before computing Welch degrees of freedom, preventing floating-point underflow on micro/nano-scale measurements (`10^-6`, `10^-12`).
- **Log-Space Exact 2×2 Fisher Test**: Computes hypergeometric tail probabilities in log-space with log-sum-exp stability alongside Pearson χ², Yates χ², OR/RR/RD, and 95% CIs (with automatic Haldane +0.5 continuity handling when a cell is zero).

### True Half-ULP Rounding-Envelope & 4-Way Classification
Every reported number carries its exact precision half-ULP (`0.5` for integers like `z = 2`, `0.5 * 10^(-d)` for decimals, `0.5 * 10^(exp-d)` for scientific notation). Automated screening outputs one of four explicit classes:
- `verified` — consistent within rounding envelope (stored in `statistical_verification_ledger.json`).
- `contradiction` — outside both two-tailed and one-tailed rounding envelopes (or CI excluding point estimate / inverted bounds / unambiguously paired CI-p conflict).
- `ambiguous` — matches one-tailed test when sidedness was unstated, non-adjacent p-value context, or asymmetric CI potentially from bootstrap/profile/exact methods.
- `not_applicable` — non-additive table column (mean/median/SD/rate/ratio/p-value) or out-of-domain parameters.

### Semantic Precision Guards (v3.0)
- **Statcheck deduplication** keys on `(file, span_start, span_end, type, df1, df2, stat, op, p)` so distinct same-line tests are never dropped.
- **CI-to-p binding guard** rejects attaching nearby `interaction`, `trend`, `heterogeneity`, `overall`, `omnibus`, `subgroup`, or contrasting-clause `p`-values to a main-effect CI.
- **Table additivity guard** skips non-additive columns (means, medians, SDs, rates, ratios, ages, scores, p-values, `±` cells, and pooled averages lying within `[min, max]`) and preserves raw unmodified table lines for exact quote back-linking.

## 2. Read-Only 4-Check Verifier (`scripts/verify_and_seal.py`)

The verifier **never mutates `/app/output/result.json`** and distinguishes blocking `hard_errors` (with exact JSON Pointer & `fix_hint`) from non-blocking `warnings`:

| Check | Name | Enforcement Rule |
|---|---|---|
| `C1` | `native_contract_and_honesty` | Enforces native `output_contract` required fields, recursive types/enums/nested properties/items, `additionalProperties: false`, native required files, zero `TODO`/`TBD`/placeholder text, and forbids `status: "completed"` when unreadable/corrupt/scanned files exist |
| `C2` | `evidence_grounding_and_calibration` | Recursively verifies every `{source_file, verbatim_quote}` against live `/input` using minus-preserving PDF/text normalization; rejects trivial `<3` alnum quotes; enforces calibrated `finding_type`/`severity` discipline and grounded evidence on confirmed errors |
| `C3` | `statistical_recomputation_integrity` | Re-verifies every `statcheck` and `k/N` percentage record in `statistical_verification_ledger.json` at full internal precision |
| `C4` | `input_bound_reproducibility_seal` | Writes `verification_report.json`, `audit_manifest.json` (binding **both** `/input` SHA-256 and `/app/output` SHA-256), `SHA256SUMS.txt`, and copies standalone `replay_stats_audit.py` |
