# Minimal Illustrative Usage Example

> **IMPORTANT**: Illustrative example only — NOT official evaluation data or formal scores.

## 1. Illustrative Input Layout
- `traces/trace_001.csv` ... `traces/trace_030.csv`: 30 load-displacement curves (`disp_mm,load_N`), including 1 flatlined sensor dropout (`trace_014.csv`), 1 upper-clipped saturation curve (`trace_021.csv`), and 1 truncated early-abort curve (`trace_027.csv`).
- `splits_benchmark.csv`: 5-split × 2-estimator (`EstA`, `EstB`) computational accuracy table where `EstB` exhibits a systematic drop and split 4 has a severe single-row anomaly.

## 2. Three-Step Invocation

```bash
SKILL_DIR=/skills/weekly-skill

python3 "$SKILL_DIR/scripts/anomaly_diagnostic_engine.py" \
  --input /tmp/demo_anom/input --work /tmp/demo_anom/work --output /tmp/demo_anom/output

python3 "$SKILL_DIR/scripts/slice_helper.py" \
  --file /tmp/demo_anom/input/splits_benchmark.csv --metric accuracy --group-by estimator

python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /tmp/demo_anom/work --output /tmp/demo_anom/output

python3 /tmp/demo_anom/output/replay_anomaly_audit.py \
  --output-dir /tmp/demo_anom/output --input-dir /tmp/demo_anom/input
```

## 3. Illustrative Findings Produced
- **Trace Cohort**: Flags `trace_014.csv` (`FLATLINE_ZERO_VARIANCE`), `trace_021.csv` (`UPPER_SATURATION_CLIPPING`), and `trace_027.csv` (`truncated_trace`) with exact cohort baseline medians and optional PNG plot `figures/trace_cohort_peaks.png`.
- **Tabular Splits**: Flags systematic estimator shift between `EstA` vs `EstB` and exact row locator for the split-4 anomaly.
- **Attribution**: Ranks competing causes with both supporting and excluding evidence, executable second-person verification steps, and follow-up experiments; `8/8` gates PASS and `replay_pass: true`.
