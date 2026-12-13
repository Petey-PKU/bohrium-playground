# Minimal Illustrative Usage Example

> **IMPORTANT**: Illustrative example only — NOT an official evaluation case or formal score.

## 1. Sample Manuscript Excerpt (`/tmp/demo_review/input/manuscript.md`)

```markdown
# Methods
We enrolled N = 120 participants randomized 1:1 into treatment (n = 60) and control (n = 60).
Two-tailed independent t-tests and logistic regression were performed in R version 4.3.

# Results
Primary endpoint improved significantly, t(118) = 1.42, p = 0.018.
Secondary response occurred in 24/60 (45.0%) treatment vs 15/60 (25.0%) control participants,
OR = 2.15 (95% CI: 1.05-1.90, p = 0.032).
```

## 2. Three-Step Invocation

```bash
SKILL_DIR=/skills/weekly-skill

python3 "$SKILL_DIR/scripts/stats_audit_engine.py" \
  --input /tmp/demo_review/input --work /tmp/demo_review/work --output /tmp/demo_review/output

python3 "$SKILL_DIR/scripts/stat_verify_cli.py" statcheck --type t --stat 1.42 --df1 118 --op "=" --p 0.018

python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /tmp/demo_review/work --output /tmp/demo_review/output

python3 /tmp/demo_review/output/replay_stats_audit.py \
  --output-dir /tmp/demo_review/output --input-dir /tmp/demo_review/input
```

## 3. Illustrative Findings Produced

1. `critical` (`confirmed_numeric_or_method_error`): `t(118) = 1.42, p = 0.018` -> exact two-tailed recomputation yields **`p = 0.158246`** (`decision_error`: non-significant at $\alpha = 0.05$).
2. `critical` (`confirmed_numeric_or_method_error`): `OR = 2.15 (95% CI: 1.05-1.90)` -> point estimate `2.15` lies **outside** `[1.05, 1.90]` (`CI_DOES_NOT_BRACKET_ESTIMATE`).
3. `major` (`confirmed_numeric_or_method_error`): `24/60 (45.0%)` -> exact Decimal `24/60 = 40.00%` (5.0 pp discrepancy).
4. `none` (`verified_consistent`): `15/60 (25.0%)` -> verified exact `25.00%`.
5. `major` (`unreported_or_missing_evidence`): A priori sample-size / power rationale not reported (explicitly distinguished from an error).
