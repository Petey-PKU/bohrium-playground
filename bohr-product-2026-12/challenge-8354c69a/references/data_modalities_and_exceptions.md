# Data Modality & Exception Handling Playbook

## 1. Supported Experimental Modalities

1. **Multi-File Raw Trace Cohorts (e.g., 197 bending/load-displacement or sensor traces)**:
   - Stage 1 automatically classifies 2–6 column numeric files as raw traces, extracts per-trace `n_points`, `peak_x`, `peak_y`, `auc_trapz`, `y_sd`, and shape flags (flatline, saturation, abrupt spike, non-monotonic axis), then compares every trace against cohort-level robust median/MAD baselines.
2. **Multi-Sheet Experimental Workbooks (`.xlsx`, e.g., 12-sheet primary workbooks)**:
   - Reads ALL named sheets via `openpyxl` (`data_only=True`) or pure-stdlib OOXML XML parser with sparse column-letter alignment (`A`, `B`, ..., `AA`). Never silently skips hidden/secondary sheets.
3. **Computational Multi-Split / Multi-Estimator Tables (CSV/TSV)**:
   - Detects categorical grouping columns (`split`, `fold`, `estimator`, `model`, `batch`, `arm`, `control`) and compares group medians against overall dispersion to separate systematic estimator/batch shifts from isolated fold anomalies.
4. **Companion MATLAB (`.m`/`.mat`) & Full Paper PDFs**:
   - Indexes `.m` processing scripts, inspects `.mat` top-level variable keys if `scipy.io` is installed, and extracts PDF text page-by-page so Stage 2 reconciles code/paper thresholds with raw data.

## 2. Exception & Edge-Case Rules

- **Missing Data / BLQ / ULOQ Tokens**: Tokens like `NA`, `NaN`, `BLQ`, `ULOQ`, `ND` are excluded from numeric averages and counted in `missing_count`/`missing_fraction` rather than coerced to `0`.
- **Missing Units in Column Headers**: Logged automatically in `source_ambiguities[]` (`missing_explicit_unit_in_header`) — never invent units!
- **Low Replicate Count ($n < 4$) or Missing Controls**: Recorded honestly in `six_elements_crossref["controls"]` and `uncertainty`; robust outlier gating is skipped below $n = 4$ rather than fabricating Z-scores.
- **Disguised / Corrupt / Unreadable Files**: Flagged with exact error code (`ERR_DISGUISED_EXTENSION`, `ERR_SCANNED_NO_TEXT`, `ERR_PERMISSION_DENIED`) and forces `status: "partial"`.
