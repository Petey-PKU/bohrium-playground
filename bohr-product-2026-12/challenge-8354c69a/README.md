# Experimental Result Interpreter & Anomaly Attributor (`experiment-anomaly-attributor`)

A deterministic-first, third-party-verifiable Agent Skill for **Experimental Result Interpretation & Anomaly Attribution** (`challenge-8354c69a`).

## Architecture Overview

1. **Stage 1 (`scripts/anomaly_diagnostic_engine.py`)**: Scans multi-file raw trace cohorts (e.g., 197+ curves), multi-sheet `.xlsx` workbooks, CSV/TSV split/batch tables, MATLAB `.m`/`.mat` files, and companion PDFs; computes OLS/Spearman trends, Iglewicz–Hoaglin Modified Z-scores, Tukey IQR fences, trace shape anomalies (flatline, saturation, abrupt spikes, truncation, non-monotonic x-axis), and systematic group/batch/estimator median shifts; optionally renders diagnostic PNGs; writes early honest `result.json` and `/app/work/anomaly_dossier.md`.
2. **Stage 2 (`scripts/slice_helper.py`)**: Enables targeted subgroup/batch stratification and with/without-outlier sensitivity recomputation while synthesizing competing causes, executable verification steps, follow-up experiments, and six-element cross-references into `/app/work/attribution_overrides.json`.
3. **Stage 3 (`scripts/finalize_and_verify.py`, `scripts/replay_anomaly_audit.py`)**: Produces `result.json`, `trend_summary.json`, `anomaly_table.json/.csv`, `cause_matrix.json`, `verification_checklist.json`, `diagnostic_report.md`, `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, and standalone `replay_anomaly_audit.py`, enforcing 8 mandatory gates (`G1`–`G8`).

## Dependencies & Limits

- Python 3.9+ standard library core (zero mandatory external dependencies); automatically leverages `openpyxl`, `matplotlib`, `scipy`, `fitz`/`pypdf` when installed.
- Never fabricates wet-lab measurements, unlogged causes, missing replicates, or assumed units; preserves all source ambiguities transparently.
