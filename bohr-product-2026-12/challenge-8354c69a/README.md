# Experiment anomaly attributor 4.1

A local tool for checking measurements and computational experiments. It records how an interpretation changes when suspect readings or splits are withheld. A completed analysis may still recommend holding a scientific decision.

## Two commands

Use Python 3.9 or newer. No setup, network service or package installation is required. In this directory run the following with a fresh work and output directory for each input. For mounted paths and the short review format see SKILL.md.

```bash
python3 scripts/audit.py inspect --input examples/input --work work --output output
python3 scripts/audit.py finish --work work --output output
```

**Simulated illustration.** In examples/input/vials.csv, V05 on row 6 reads 21.0 mV. The draft on line 2 says 12.0 mV. Check the instrument export before changing either record. The median is 10.05 and the median absolute deviation (MAD) is 0.15. The robust deviation exceeds 3.5. The mean of all six readings is 71/6 mV. The remaining five average 10.0 mV. These two review findings concern the same vial. The comparison cannot establish contamination.

Illustrative excerpt from the first anomaly in result.json

```json
{
  "specimen_id": "V05",
  "original_coordinate": "row:6",
  "observed": 21.0,
  "baseline": 10.05,
  "kind": "robust_outlier"
}
```

## Workorder and review

Supply UTF-8 case.json with case_id, task.md and actual files. State the hypothesis, variables, controls, instrument, batch, resource limits, safety and approval boundaries. For experiments specify a machine-readable design. Nested folders are allowed. Keep unrelated files outside the input. Hidden paths and symbolic links are excluded. Use only trusted local files of manageable size.

- inspect writes a partial checkpoint before analysis and refreshes it after analysis. Read review_brief.md first. Its previews show at most ten items per category. facts.json and evidence_index.jsonl retain the full records. Each E identifier selects a source, physical coordinate, original quote or value and authority. CSV coordinates count physical lines including preambles, ending at the final line for multiline cells. Text lines and spreadsheet rows start at one. JSON uses escaped JSON pointers.
- Save supplementary judgments as work/agent_review.json. finish accepts `--review work/agent_review.json` or reads that file automatically if present. Use an empty object to run without commentary. Add findings by claim_id. Supply a complete `competing_causes` list (legacy key `causes`) to replace the defaults, or omit it to retain them. Order two or three distinct mechanisms by verification priority. Give each a hypothesis, support and counterevidence. The first check should distinguish them. Give different if_confirmed and if_rejected decisions. Put observations in assessment. The CSV retains those observations in finding. Optional status values are pending_verification, hold_for_review, conflict_open, reconciled and blocked_missing_data.
- Optional top-level fields include summary (string), limits and uncertainty (arrays of strings), design overrides keyed by the six elements, change_records, citations and native. Copy citations from the index in the form `{"evidence_id":"E00001","source_file":"...","original_coordinate":"...","quote_or_value":"..."}`.
- Custom workorder fields belong under native. Computed fields and recognized aliases take precedence. Required fields that cannot be inferred need an explicit value or a documented partial. Supported contracts include required_fields, fields, field lists and recursive JSON schemas. The implementation checks objects, arrays, required and additional properties, scalar types, enum, const, lengths, numeric bounds, patterns, local JSON-pointer references, composition and conditionals. Closed objects drop undeclared keys at each level. See scripts/native.py for the alias dictionary. It does not certify every JSON Schema dialect. Check external references, formats, unevaluated keywords and prose conditions separately.
- finish returns must_fix for unresolved fields, wrong types or inconsistent citations. Check the review file and rerun finish. Rerun inspect for changed sources or damaged working files. Scientific uncertainty remains visible in the report. Warnings describe noncritical issues. A valid command may exit successfully with a partial analysis. Missing evidence cannot certify clean data. Unreadable sources, unavailable required experiments or no usable observations block completion.

## What to supply and verify

### Instrument curves

Use CSV, TSV, DAT, ASC or TXT with a response header such as Load, Force or Stress and a displacement, deflection, extension or strain header. Time is a fallback. Include units in headers or an adjacent units row. Ambiguous channels require manual selection. The first recorded maximum retains its physical row, paired axis value and zero-based index without intermediate rounding. The scan holds a response vector for one trace at a time. Axis reversals, isolated jumps and a plateau may reflect genuine behavior. A clipped peak is a lower bound if clipping is verified.

Use specimen_id, group and reported_peak_N in a register, or explicit file names. Set stratify_by to a header or list and control_group to the reference label. Check joins for missing, repeated or conflicting records. An unambiguous consensus group may be used while disputed row values remain excluded from formula verification. Cohorts separate response family, source unit and stratum. For four or more comparable traces the peak screen uses |0.67448975 × deviation / MAD| ≥ 3.5. With zero MAD require a departure above the larger of 5% of the absolute median and 1e−12. Shape rules and operands appear in screens.

For a flat-top plateau at peak, check both ends and the adjacent shoulders against raw rows. Confirm controller range, ADC counts and overload flags before attributing clipping. Inspect independent force and deformation records for slip or yielding. Compare group means with each suspect specimen held out separately and with all flags withheld together. Keep the original measurements in every analysis.

MATLAB files are never executed. Review assignments, channel selectors, filters, threshold conditions and calculation lines. The static interpreter supports scalar and elementwise arithmetic, numeric matrix columns, a leading window, min, max, mean, median, abs and centered moving means. It cannot certify arbitrary filters, branches, dynamic code or the revision actually used. Confirm units and provenance even on agreement within a relative tolerance of 1e−6 or absolute tolerance of 1e−8.

### New classification experiment or recorded folds

Illustrative case.json section for a table with features x1 and x2 and a class label.

```json
{
  "experiment": {
    "dataset": "measurements.csv",
    "target": "class",
    "features": ["x1", "x2"],
    "splits": 5,
    "seed": 61,
    "estimators": ["NearestCentroid", {"name":"kNN","k":3}],
    "metrics": ["accuracy", "error_rate"]
  }
}
```

Default stratified folds use a single seeded Python RNG, class labels in lexical order and round-robin allocation after shuffling each class. Indices are zero-based in eligible data order. For repeated holdout set split_strategy to repeated_holdout and test_size to a fraction. Each seed defaults to seed plus the zero-based repetition number. Set standardize to true to fit scale and location on training data only. Do not conflate these splits with another implementation. Preserve the recorded physical row map.

For built-in kNN, inspect `runs[].neighbor_geometry` in calculation_ledger.json. In held-out order, each record gives the feature tuple, the k voting neighbors and first_excluded (null if the entire training set votes). Audit squared distances and index ties before inferring a label issue. If sample_id_column is null, match the exact ordered feature tuple and original CSV row to an export manifest, then use batch and acquisition timestamps to check the original log. Keep ambiguous duplicates unresolved. Model agreement alone cannot verify a label.

After independent verification, compare both scenarios with the original run. The following illustrative correction uses physical CSV row 12, including headers. Replace the row and label with verified values. Frozen indices isolate the label change. Regenerated strata repeat the native split algorithm with corrected labels and the original seed. Both refit from scratch without editing the source.

```bash
python3 scripts/audit.py calculate --input input --batch '[{"label_corrections":{"12":"B"},"split_policy":"frozen_indices"},{"label_corrections":{"12":"B"},"split_policy":"regenerated_strata"}]'
```

Built-in classifiers include Euclidean centroid, uniform kNN, GaussianNB, regularized LDA and ridge, fixed-step multinomial logistic regression and Gini trees or stumps. Inspect effective parameters. Live metrics include accuracy, error_rate, macro F1, precision, recall and balanced accuracy. Unsupported models or parameters require review. An explicit backend of sklearn requests an existing scikit-learn installation and will report failure if unavailable. No automatic download or substitution occurs.

Precomputed tables need split, estimator and named metrics. Higher accuracy, F1, AUC and R² are favorable. Lower error_rate, loss, MAE, RMSE and MSE are favorable. Training counts, test counts and seeds are metadata. Duplicate keys are quarantined in full. Signed differences use A minus B, independent of which direction is preferred. For n non-ties the exact two-sided sign probability is the smaller of 1 and twice the lower binomial tail under probability 1/2. All ties give 1. A constant difference has no defined paired t statistic. Fold overlap compromises inferential independence. Treat p as descriptive. Check leave-one-out results and sample identities before recommending a model.

### Workbooks and papers

summary.sheets counts parsed workbook tabs, including specimen registers and experimental datasets. For a paper comparison, follow raw_evidence_id and paper_evidence_id through the ledger even if a closed contract omits those fields. Trace the ID column and nonmissing cells behind a count. One entry per ID means reported once. Instrument repeats require acquisition records. A value above a review limit triggers review. Formal disposition depends on the applicable release rules.

XLSX and XLSM are read as OOXML with sheet relationships, strings, physical cell addresses and cached formula values. No macros, formula engine, merged-header inference across empty cells or date-style interpretation. Preserve identifiers and units. Inspect multi-header inference in sheets. The numeric screen uses the group median and MAD with at least five readings and an absolute modified deviation above 3.5. A single departure from identical peers is flagged separately when MAD is zero. Supply inclusive min and max bounds in case.json under thresholds keyed by exact column label or `Sheet!B`. Verify the unit and threshold against the original method. Least-squares trends against physical row describe ordering only. Confirm the independent variable before interpreting a slope.

All nonblank lines of Markdown and plain text and JSON leaves are indexed. Use explicit Sheet!B9 references, or unique sample IDs and field or unit cues. Named-sheet means and sample counts require a unique numeric field. A count means nonmissing readings and may differ from the number of independent samples. The comparison preserves raw and claimed values. Mismatched units suppress subtraction. Check rounding, grouping and definitions manually. Review unresolved_claims and the complete evidence index for missed or ambiguous language. No claim that every free-text statement is machine-interpretable.

PDF text extraction can use an existing pdftotext executable, pypdf, PyPDF2 or PyMuPDF. Without these, only limited literal streams may be exposed. Such streams remain unverified. Empty pages or failed extraction require checking the original page or OCR. Generated page labels never supply evidence. No software is installed by the scripts.

## Handoff and reproducibility

| File | How to use it |
|---|---|
| result.json | Native contract, case identity and allowed findings |
| anomaly_report.md | Main conclusion, comparisons, decision conditions and limits |
| attribution_checklist.csv | Assign each finding to an owner, record results on a separate working copy |
| calculation_ledger.json | Resolve calculation_id through calculation_index and its JSON pointer. Follow evidence_id to the original coordinate. Check arithmetic and review separately |
| replay_manifest.json | Input digests, review and expected output hashes for the same tool release |

Optional commands from the package directory

```bash
python3 scripts/audit.py evidence --work work --query V05 --limit 5
python3 scripts/audit.py calculate --input examples/input --batch '[{"op":"stats","values":[9.8,10,10.1,10.2,21,9.9]},{"op":"sensitivity"}]'
python3 scripts/audit.py replay --input examples/input --output output
python3 -B -W error eval_kit/evaluate.py
```

calculate also reads `--batch @work/jobs.json`. For split analyses supply `{"op":"experiment","exclude_rows":[2],"exclude_splits":["4"]}`. Row removal precedes training or grouping. Split deletion rebuilds summaries and comparisons without reallocating the holdout. Curve sensitivity uses the detected flags. Replay recomputes from the original inputs and stored review using the installed scripts. It compares the bundle byte for byte and returns replay_pass=true when reproducible and free of structural errors. This is a consistency check, not an independent scientific certification. Keep the raw files, workorder, tool version and dependency environment. Review ill-formed data or changed contracts before rerunning.

The portable evaluation runs the simulated example, tests tamper detection and recovery, and exercises all three pathways with small synthetic inputs. It checks plateau endpoints and exclusion effects, workbook and paper links, review wording and workflow states, hypothesis replacement, neighbor distances, provenance and both correction policies. In a development checkout, --full adds independent stress and fault tests. Set --work to an existing scratch parent.
