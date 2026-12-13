# Anomaly Thresholds, Trend Metrics & 8-Gate Specification

## 1. Transparent Reproducible Thresholds (`templates/anomaly_thresholds.json`)

- **Robust Row / Cohort Outlier Detection**:
  - Iglewicz–Hoaglin Modified Z-score: $M_i = 0.67448975 \cdot (x_i - \tilde{x}) / \text{MAD}$; flagged at $|M_i| \ge 3.5$ (`moderate`), $|M_i| \ge 5.0$ (`severe`).
  - Tukey IQR Fences: mild $[Q_1 - 1.5\cdot\text{IQR},\; Q_3 + 1.5\cdot\text{IQR}]$, extreme $[Q_1 - 3.0\cdot\text{IQR},\; Q_3 + 3.0\cdot\text{IQR}]$.
- **Raw Curve / Trace Shape Diagnostics**:
  - `FLATLINE_ZERO_VARIANCE`: $\text{SD} \le 10^{-12}$ on $n \ge 3$ points.
  - `UPPER_SATURATION_CLIPPING` / `LOWER_SATURATION_CLIPPING`: $\ge 10\%$ of samples ($\ge 5$ points) pinned at exact trace ceiling/floor.
  - `ABRUPT_SPIKE_OR_FRACTURE_DROP`: first difference exceeds $\text{median}(|\Delta y|) + 8 \cdot \text{MAD}(|\Delta y|)/0.6745$ and $> 15\%$ of total span.
  - `truncated_trace`: trace length $< 50\%$ of cohort median point count.
  - `NON_MONOTONIC_INDEPENDENT_AXIS`: $> 5\%$ decreasing steps along the primary independent axis.
- **Group / Batch / Split / Estimator Shift Detection**:
  - Compares each group's median against overall median via $|0.6745(\tilde{x}_g - \tilde{x})/\text{MAD}| \ge 2.5$ (requires $\ge 2$ groups of size $\ge 2$).

## 2. Eight Mandatory Verification Gates (`G1`–`G8`)

| Gate | Name | Enforcement Rule |
|---|---|---|
| `G1` | `artifacts_complete` | All expected deliverables exist and are non-empty under `/app/output/` |
| `G2` | `five_segments_and_six_elements` | All 5 segments (`trends`, `anomalies`, `candidate_causes`, `verification_steps`, `followup_experiments`) and all 6 cross-referenced elements present |
| `G3` | `anomaly_row_file_provenance` | Every anomaly cites an existing `/input` file, exact `locator`, and `threshold_used` |
| `G4` | `statistical_recomputation_integrity` | Re-checks Modified Z-score arithmetic against reported observed/median/MAD values |
| `G5` | `hypothesis_and_actionability_discipline` | Every cause has supporting evidence, excluding/counter-evidence, and causation guard; blocks vague verification actions |
| `G6` | `ambiguity_and_status_honesty` | Preserves grounding notice and blocks `status: "completed"` when unreadable/corrupt inputs exist |
| `G7` | `verification_and_followup_linkage` | Every verification step and follow-up experiment links to a valid `cause_id` |
| `G8` | `output_contract_compliance` | Verifies `case_id`, core fields, and all dynamic `/input/case.json` `output_contract` fields |
