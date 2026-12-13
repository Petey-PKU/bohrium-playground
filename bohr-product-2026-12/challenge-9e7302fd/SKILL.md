---
name: methods-stats-auditor
description: "Audit full scientific manuscripts across all five methodological & statistical facets (study design, variable definitions, statistical methods, sample size & power, results reporting) using exact pure-Python statcheck p-value recomputation (t/F/chi2/z/r), confidence-interval bracketing & p-alignment, Decimal k/N percentage & table-total reconciliation, GRIM/FDR/power calculators, calibrated finding types/severities without forcing defects, and 8-gate third-party replay verification. Trigger for 研究方法与统计审查, 统计核验, statcheck, 样本量与效能审查, 论文方法审查, or methodological peer review."
---

# Research Methods & Statistical Auditor (`methods-stats-auditor`)

Deterministic-first Skill for evidence-anchored methodological and statistical peer review of full scientific manuscripts.

## Fast 3-Step Execution Protocol (Follow Strictly)

Resolve `SKILL_DIR` first (default `/skills/weekly-skill`, or directory containing this `SKILL.md`):

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
```

### Step 1 — Run Deterministic Statistical Scanner & Early Checkpoint (1 Command)
Read-only inventory of `/input`, SHA-256 hashing, section segmentation, automated `statcheck` (`t`, `F`, `χ²`, `z`, `r`) with rounding envelopes, CI bracketing/symmetry/p-alignment, `k/N` percentage arithmetic, table Total conservation, cross-section `N` scan, five-facet reporting signal scan, early honest `/app/output/result.json`, and `/app/work/review_dossier.md`:

```bash
python3 "$SKILL_DIR/scripts/stats_audit_engine.py" \
  --input /input \
  --work /app/work \
  --output /app/output
```

*(Never mutate `/input`.)*

### Step 2 — Full-Text Methodological Review & On-Demand Statistical Calculator
1. Read `/input/case.json`, `/input/task.md`, `/app/work/review_dossier.md`, and the actual full manuscript text under `/input`.
2. Evaluate all 5 core facets (`study_design`, `variable_definitions`, `statistical_methods`, `sample_size_and_power`, `results_reporting`) and cross-map applicable dimensions among the 6 academic review dimensions.
3. For any additional reported statistic, CI, percentage, summary-stat two-sample t-test (`mean ± SD, n`), `2x2` contingency table (exact Fisher / Pearson χ² / OR / RR), integer-scale mean (GRIM), multiple-testing family (Bonferroni / Benjamini-Hochberg FDR), or sample-size check, run `stat_verify_cli.py` (never do distribution/p-value math mentally):

```bash
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" statcheck --type t --stat 2.45 --df1 38 --op "=" --p .019
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" ci --est 1.45 --low 1.12 --high 1.88 --scale ratio --p 0.004
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" pct --k 18 --n 50 --reported 36.0
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" two-sample-t --m1 12.4 --sd1 3.1 --n1 30 --m2 10.1 --sd2 2.8 --n2 30
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" two-by-two --a 24 --b 36 --c 15 --d 45
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" grim --mean 3.45 --n 12
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" adjust --method bh --pvals 0.004,0.021,0.048,0.12
python3 "$SKILL_DIR/scripts/stat_verify_cli.py" power-n --d 0.5 --alpha 0.05 --power 0.80
```

4. Start from the pre-filled `/app/work/review_overrides_template.json` (which already scaffolds all 5 facets and dynamic `output_contract` fields), add grounded methodological findings with exact verbatim quotes, and save as `/app/work/review_overrides.json`.

### Step 3 — Finalize Author-Ready Review Sheet & Enforce 8-Gate Verification
Merge `/app/work/review_overrides.json`, render `result.json`, `review_checklist.json/.csv`, `statistical_verification_ledger.json`, `review_report.md`, `SHA256SUMS.txt`, and run both the 8-gate verifier and standalone third-party replay:

```bash
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /app/work \
  --output /app/output

python3 /app/output/replay_stats_audit.py \
  --output-dir /app/output \
  --input-dir /input
```

**Do NOT finish until `verification_report.json` reports `"overall_pass": true` (8/8 gates) AND `replay_stats_audit.py` reports `"replay_pass": true`.**

---

## Non-Negotiable Grounding, Calibration & Honesty Rules

1. **No Forced or Planted Defect Verdicts**: If a design choice, test, or statistic is genuinely sound and consistent, explicitly record `finding_type: "verified_consistent"` with `severity: "none"`. Never invent flaws to pad the review.
2. **Never Conflate Missing Reporting With Error**:
   - `confirmed_numeric_or_method_error`: proven contradiction/error with verified verbatim quote + recomputation proof (e.g., p-value outside rounding envelope, CI excluding point estimate, `k/N` mismatch, table sum conflict, inappropriate test for paired/clustered data).
   - `unreported_or_missing_evidence`: manuscript omits information (e.g., power rationale, missing-data strategy, blinding) — NEVER accuse the author of an error when it is simply unreported!
   - `reporting_norm_gap`: incomplete statistical reporting (e.g., `p < 0.05` without exact `p`, missing CI/effect size/df).
   - `advisory_suggestion`: optional sensitivity/robustness check (`severity` must be `advisory` or `minor`, never `critical`/`major`).
   - `needs_human_verification`: unreadable scanned figure/table or missing supplementary material (`severity: "none"`).
3. **Calibrated Severities**: Reserve `critical` strictly for errors that invalidate or reverse a primary claim (e.g., decision-changing p-value mismatch, CI excluding estimate, fatal design/pseudoreplication flaw).
4. **Verbatim Location Grounding**: Every `confirmed_numeric_or_method_error` MUST include `{source_file, section, locator, verbatim_quote}` verified verbatim against `/input`.
5. **Honest Status**: Set `status: "partial"` whenever any manuscript page, table, or supplement is unreadable, corrupt, or scanned without a text layer.

## Deliverables Under `/app/output/`
- `result.json` — Contract-complete top-level output (`case_id`, all `output_contract` fields, `status`, `facet_assessments`, `six_dimension_coverage`, `findings`, `statistical_verification`, `sources`, `uncertainty`, `change_records`, `verification`)
- `review_checklist.json` & `review_checklist.csv` — Author-ready itemized review sheet
- `statistical_verification_ledger.json` — Complete exact `statcheck`, CI, percentage, table-total, and `N`-flow audit records
- `review_report.md` — Structured peer-review report with verbatim quotes and revision roadmap
- `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, `replay_stats_audit.py` — Independent third-party replay suite

## Included Reference Resources
- Five-facet & 6-dimension taxonomy: `templates/methods_stats_checklist.yaml`
- Output JSON schema: `schemas/result_schema.json`
- Statistical verification & 8-gate rubric: `references/statistical_review_rubric.md`
- Calibration & exception playbook: `references/calibration_and_exception_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
