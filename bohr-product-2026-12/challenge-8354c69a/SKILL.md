---
name: experiment-anomaly-attributor
description: "Interpret experimental results and attribute anomalies across multi-file raw traces (e.g., bending/load/time-series curves), multi-sheet Excel workbooks, computational split/estimator tables, MATLAB scripts, and companion papers. Delivers five structured segments (trends, exact row/trace-localized anomalies with reproducible Modified-Z/IQR/shape thresholds, ranked competing causes with support vs exclusion evidence, second-person verification steps, and follow-up experiments), cross-references all six experimental design elements, preserves source ambiguities without fabricating wet-lab measurements, optionally renders diagnostic PNGs, and enforces 8-gate third-party replay verification. Trigger for 实验结果解释与异常分析, 实验数据判读, 异常归因, curve/trace anomaly detection, batch shift diagnostics, or experimental root-cause verification."
---

# Experimental Result Interpreter & Anomaly Attributor (`experiment-anomaly-attributor`)

Deterministic-first Skill for auditing raw experimental traces, multi-sheet workbooks, computational split/estimator benchmarks, and logs into reproducible five-part diagnostic reports.

## Fast 3-Step Execution Protocol (Follow Strictly)

Resolve `SKILL_DIR` first (default `/skills/weekly-skill`, or directory containing this `SKILL.md`):

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
```

### Step 1 — Run Deterministic Signal, Multi-Sheet & Trace Diagnostic Engine (1 Command)
Read-only inventory of `/input`, SHA-256 hashing, multi-sheet `.xlsx` + CSV/TSV + raw trace cohort scanning (scales smoothly across 197+ trace files), robust statistics (median, IQR, MAD, Modified Z, Tukey fences, OLS/Spearman trends, flatline/saturation/spike/truncation detection, group/batch/estimator shift analysis), optional diagnostic PNG rendering under `/app/output/figures/`, early honest `/app/output/result.json`, and `/app/work/anomaly_dossier.md`:

```bash
python3 "$SKILL_DIR/scripts/anomaly_diagnostic_engine.py" \
  --input /input \
  --work /app/work \
  --output /app/output
```

*(Never mutate `/input`.)*

### Step 2 — Domain Grounding, Subgroup Sensitivity & Competing-Cause Elimination
1. Read `/input/case.json`, `/input/task.md`, `/app/work/anomaly_dossier.md`, and any companion papers, MATLAB `.m` scripts, or instrument logs under `/input`.
2. Use `slice_helper.py` to test subgroup/batch/estimator breakdowns, paired split comparisons, or sensitivity with/without flagged outlier rows (never do mental summary recalculation):

```bash
python3 "$SKILL_DIR/scripts/slice_helper.py" \
  --file /input/experiment_data.xlsx --sheet Sheet1 \
  --metric yield_mg --group-by batch --exclude-rows 14,29

python3 "$SKILL_DIR/scripts/slice_helper.py" \
  --file /input/splits.csv --metric accuracy --group-by estimator --pair-by split
```

3. Start from the pre-filled `/app/work/attribution_overrides_template.json` (which already contains every detected `output_contract` field and Stage 1 `cause_id`s), refine all 5 segments (`trends`, `anomalies`, `candidate_causes`, `verification_steps`, `followup_experiments`), cross-reference all 6 experimental design elements (`hypotheses_and_variables`, `controls`, `equipment_and_materials`, `timeline_cost`, `parameter_ranges`, `risks_and_anomalies`), preserve every `source_ambiguities` entry, and save as `/app/work/attribution_overrides.json`.

### Step 3 — Finalize Deliverables & Enforce 8-Gate Verification
Merge `/app/work/attribution_overrides.json`, render all structured tables/reports/`result.json`/`SHA256SUMS.txt`, and run both the 8-gate verifier and standalone third-party replay:

```bash
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /app/work \
  --output /app/output

python3 /app/output/replay_anomaly_audit.py \
  --output-dir /app/output \
  --input-dir /input
```

**Do NOT finish until `verification_report.json` reports `"overall_pass": true` (8/8 gates) AND `replay_anomaly_audit.py` reports `"replay_pass": true`.**

---

## Non-Negotiable Grounding & Scientific Honesty Rules

1. **Zero Fabricated Measurements, Causes, or Replicates**: Report only quantities computed from actual supplied files. Never invent wet-lab root causes, calibration records, or missing replicates.
2. **Preserve Source Ambiguities Explicitly**: If source headers omit units, method definitions, or pass/fail thresholds, record them transparently in `source_ambiguities[]` instead of silently guessing.
3. **Exact Coordinate & Threshold Provenance**: Every anomaly MUST cite `{source_file, locator, column, observed_value, baseline_median, threshold_used}` so a second researcher can independently recompute it.
4. **Competing-Cause Elimination Discipline**: Never output a single speculative mechanism. Every candidate cause MUST include `supporting_evidence`, `excluding_or_counter_evidence`, `correlation_vs_causation_risk`, and a `discriminating_test`.
5. **Executable Second-Person Verification**: Never write vague steps like `"check data quality"`. Specify exact files, rows/traces, groups, recomputations, and expected discriminating outcomes, linked to a `cause_id`.
6. **Honest Case Status**: Set `status: "partial"` whenever any input workbook, trace, log, or PDF is unreadable, corrupt, or missing a text layer.

## Deliverables Under `/app/output/`
- `result.json` — Contract-complete top-level output (`case_id`, all `output_contract` fields, 5 segments, `six_elements_crossref`, `source_ambiguities`, `sources`, `uncertainty`, `change_records`, `verification`)
- `trend_summary.json`, `anomaly_table.json`, `anomaly_table.csv` — Exact reproducible trends & localized anomalies
- `cause_matrix.json`, `verification_checklist.json` — Ranked competing causes, verification steps, and follow-up plans
- `diagnostic_report.md` — Executive five-part diagnostic report (+ `figures/*.png` if `matplotlib` available)
- `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, `replay_anomaly_audit.py` — Independent third-party replay suite

## Included Reference Resources
- Reproducible statistical & shape thresholds: `templates/anomaly_thresholds.json`
- Output JSON schema: `schemas/result_schema.json`
- Threshold formulas & 8-gate specification: `references/anomaly_thresholds_and_gates.md`
- Modality handling & exception playbook: `references/data_modalities_and_exceptions.md`
- Minimal illustrative example: `examples/minimal_example.md`
