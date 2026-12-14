---
name: methods-stats-auditor
description: "Audit full scientific manuscripts across research design, variable definitions, statistical methods, sample size/power, and results reporting using pure-Python exact statcheck p-value recomputation (t/F/chi2/z/r with true half-ULP rounding envelopes), CI bracketing & p-alignment, Decimal k/N percentages, scale-invariant Student/Welch t-tests, exact 2x2 Fisher/chi2/OR/RR, GRIM, Bonferroni/Holm/BH adjustments, native output_contract precedence, and read-only input-bound replay verification. Trigger for 研究方法与统计审查, 统计核验, statcheck, 样本量与效能审查, 论文方法审查, or methodological peer review."
---

# Research Methods & Statistical Auditor (`methods-stats-auditor` v3.1)

Native-contract-first Skill for evidence-anchored, high-precision methodological and statistical peer review of full scientific manuscripts.

## Execution Protocol (3 Fast Steps)

All script paths below use the Harbor install path `/skills/weekly-skill/scripts/` directly (so commands remain self-contained across independent tool calls; for local testing outside Harbor, substitute this skill's directory).

### Step 1 — Read Workorder & Run Read-Only Inspection + Indexing (1 Command)
Read `/input/case.json` and `/input/task.md` completely. **The workorder's native `output_contract` (exact field names, types, enums, nesting, closed-schema rules, and required output files) is authoritative for `/app/output/result.json`.**

Run Step 1 once to hash `/input`, build `/app/work/evidence_index.jsonl`, run provisional statistical screening into `/app/output/statistical_verification_ledger.json`, write `/app/work/review_brief.md`, and save an honest early `partial` checkpoint at `/app/output/result.json`:

```bash
python3 /skills/weekly-skill/scripts/inspect_and_index.py \
  --input /input --work /app/work --output /app/output
```

*(Never mutate `/input`. Never rerun Step 1 as a repair after you have authored `/app/output/result.json`.)*

### Step 2 — Author Native Deliverable Using Batchable Calculators & Indexed Evidence
1. Read `/app/work/review_brief.md` and inspect the actual manuscript text and tables under `/input`. **Treat every Step 1 screening classification as a provisional candidate that must be confirmed against its surrounding manuscript context** (hypothesis, sidedness, subgroup/interaction scope, and table definitions). Pull exact passages on demand:
   ```bash
   python3 /skills/weekly-skill/scripts/stat_verify_cli.py evidence --work /app/work --search "randomiz|power|Bonferroni"
   python3 /skills/weekly-skill/scripts/stat_verify_cli.py evidence --work /app/work --id E0001
   ```
2. Cover **all 5 core methodological facets** (`study_design`, `variable_definitions`, `statistical_methods`, `sample_size_and_power`, `results_reporting`) AND cross-map **all 6 academic review dimensions** (`factual_verification`, `citation_support`, `method_design`, `statistical_reporting`, `argument_chain`, `academic_norms`), plus any case-specific facets requested by `/input/task.md`.
3. **Never compute distributions, p-values, CIs, Fisher tests, Welch df, GRIM, FDR, or power mentally.** Verify multiple statistics in **one batch call** (or single subcommands `statcheck`, `ci`, `pct`, `two-sample-t`, `two-by-two`, `grim`, `adjust`, `power-n`):
   ```bash
   python3 /skills/weekly-skill/scripts/stat_verify_cli.py batch --json '[
     {"id":"primary_t","op":"statcheck","type":"t","stat":"2.45","df1":38,"p_op":"=","p":"0.019"},
     {"id":"table2_or","op":"two-by-two","a":24,"b":36,"c":15,"d":45},
     {"id":"group_diff","op":"two-sample-t","m1":12.4,"sd1":3.1,"n1":30,"m2":10.1,"sd2":2.8,"n2":30},
     {"id":"fdr_check","op":"adjust","method":"bh","pvals":[0.004,0.021,0.048,0.12]}
   ]'
   ```
4. **Write `/app/output/result.json` directly in the exact native `output_contract` shape** (preserving `case_id`, exact field names/types/enums, honest `status`, `sources`, `uncertainty`, and `change_records`).
   - Adapt finding/severity labels to native schema enums whenever the workorder defines them; when schema is open, follow `schemas/result_schema.json`.
   - Keep routine verified statistical checks exclusively in `/app/output/statistical_verification_ledger.json` so primary `findings` stay high-signal (include concise `verified_consistent` entries only for key primary endpoints or clean-manuscript confirmation).
   - If the workorder sets `additionalProperties: false`, keep `result.json` strictly closed and place extended artifacts (`statistical_verification_ledger.json`, `review_report.md`, `review_checklist.csv`) as companion files.
   - Optionally render `review_report.md` and `review_checklist.csv` (read-only on `result.json`):
     ```bash
     python3 /skills/weekly-skill/scripts/stat_verify_cli.py render-report \
       --result /app/output/result.json --output /app/output
     ```
   - If the case requires an editable Office/slide/diagram deliverable, also render real PDF/PNG previews using preinstalled tools.

### Step 3 — Read-Only Verification & Input-Bound Replay Seal
Run both verification and third-party replay together (chained with `&&`). The verifier **never mutates** `/app/output/result.json`:

```bash
python3 /skills/weekly-skill/scripts/verify_and_seal.py --work /app/work --output /app/output \
  && python3 /app/output/replay_stats_audit.py --output-dir /app/output --input-dir /input
```

**Do NOT finish until `verify_and_seal.py` reports `"overall_pass": true` AND `replay_stats_audit.py` reports `"replay_pass": true`.** If `hard_errors` is non-empty, inspect each JSON Pointer and `fix_hint`, patch only the affected fields in `/app/output/result.json` (never rerun Step 1), and re-run Step 3 (at most 2 repair passes).

---

## Scientific Grounding & Calibration Discipline

1. **Five-Question Standard for Every Formal Finding**: State (1) exact source location (`source_file`, `section`, `locator`, substantive verbatim quote), (2) what the authors claim, (3) why recomputation, data, or design supports or contradicts it, (4) impact on primary conclusions, and (5) minimal actionable author revision.
2. **No Forced or Planted Defect Verdicts**: If a study design, test, or primary statistic is genuinely sound, explicitly record `verified_consistent` (`severity: "none"`) rather than inventing flaws.
3. **Never Conflate Missing Reporting With Error**:
   - `confirmed_numeric_or_method_error`: proven contradiction with verified verbatim quote + deterministic recomputation or design proof (confirm rounding envelopes, sidedness, and CI-to-p attribution in full text!).
   - `unreported_or_missing_evidence`: manuscript omits information (e.g., power rationale, missing-data strategy, blinding) — NEVER call an unreported item a proven error.
   - `reporting_norm_gap`: incomplete statistical reporting (e.g., `p < 0.05` without exact `p`, missing CI/effect size/df).
   - `advisory_suggestion`: optional robustness/sensitivity check (`severity`: `advisory` or `minor` only).
   - `needs_human_verification`: scanned/unreadable figure/table, missing supplement, or ambiguous context (`severity: "none"`).
4. **Honest Status**: Keep `status: "partial"` (or `"blocked"`) whenever any manuscript page, table, or supplement is unreadable, zero-byte, corrupt, or scanned without text. Never leave `TODO`, `TBD`, or Step 1 checkpoint text in deliverables.

## Reference Resources
- Five-facet & six-dimension taxonomy: `templates/methods_stats_checklist.yaml`
- Default open-contract schema: `schemas/result_schema.json`
- Math formulas & 4-check verifier spec: `references/statistical_review_rubric.md`
- Calibration & exception playbook: `references/calibration_and_exception_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
