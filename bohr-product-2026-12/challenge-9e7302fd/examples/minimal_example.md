# Minimal Illustrative Usage Example (v3.0 — Illustrative Only, Not Official Case Results)

## 1. Illustrative Input (`/input/`)
- `/input/case.json`:
  ```json
  {
    "case_id": "example_rct_01",
    "output_contract": {
      "required": ["case_id", "status", "summary", "findings", "sources", "uncertainty"],
      "properties": {
        "case_id": {"type": "string"},
        "status": {"type": "string", "enum": ["completed", "partial", "blocked"]},
        "summary": {"type": "string"},
        "findings": {"type": "array"},
        "sources": {"type": "array"},
        "uncertainty": {"type": "array"}
      }
    }
  }
  ```
- `/input/manuscript.md`:
  > **Methods**: Sixty patients (n = 30 per arm) were randomized 1:1. Two-tailed alpha = 0.05.
  > **Results**: Primary endpoint differed between arms, t(58) = 1.62, p = 0.021. Responder rate was 18/30 (60.0%) vs 9/30 (30.0%). Subgroup OR = 2.00, 95% CI [1.40, 2.85], interaction p = 0.70.

## 2. Three-Step Invocation

```bash
# Step 1: Read-only inventory, evidence indexing, provisional screening & early partial checkpoint
python3 /skills/weekly-skill/scripts/inspect_and_index.py \
  --input /input --work /app/work --output /app/output

# Step 2: Batch statistical verification & on-demand evidence lookup
python3 /skills/weekly-skill/scripts/stat_verify_cli.py batch --json '[
  {"id":"primary_t","op":"statcheck","type":"t","stat":"1.62","df1":58,"p_op":"=","p":"0.021"},
  {"id":"resp_2x2","op":"two-by-two","a":18,"b":12,"c":9,"d":21}
]'

# Write grounded native /app/output/result.json directly, then optionally render Markdown/CSV:
python3 /skills/weekly-skill/scripts/stat_verify_cli.py render-report \
  --result /app/output/result.json --output /app/output

# Step 3: Read-only 4-check verification & input-bound replay seal (chained with &&)
python3 /skills/weekly-skill/scripts/verify_and_seal.py --work /app/work --output /app/output \
  && python3 /app/output/replay_stats_audit.py --output-dir /app/output --input-dir /input
```

## 3. Illustrative Output Excerpt (`result.json`, clearly marked as illustrative)
```json
{
  "case_id": "example_rct_01",
  "status": "completed",
  "summary": "Primary t-test contains a decision-changing p-value mismatch (t(58)=1.62 gives two-tailed p=0.1107, not 0.021); responder 2x2 counts are consistent (Fisher p=0.0370); subgroup OR CI is NOT flagged against interaction p=0.70; a priori sample-size rationale is unreported.",
  "findings": [
    {
      "finding_id": "F001",
      "facet": "results_reporting",
      "finding_type": "confirmed_numeric_or_method_error",
      "severity": "critical",
      "title": "Decision-changing p-value mismatch on primary endpoint t(58) = 1.62",
      "evidence": [
        {
          "source_file": "manuscript.md",
          "section": "Results",
          "locator": "line:2",
          "verbatim_quote": "t(58) = 1.62, p = 0.021"
        }
      ],
      "rationale": "Exact two-tailed recomputation for t(58)=1.62 yields p=0.11065 (rounding envelope [0.10955, 0.11177]; one-tailed p=0.05532), reversing statistical significance at alpha=0.05.",
      "revision_suggestion": "Re-verify the primary test statistic, degrees of freedom, and p-value directly against source output and revise significance claims accordingly."
    },
    {
      "finding_id": "F002",
      "facet": "sample_size_and_power",
      "finding_type": "unreported_or_missing_evidence",
      "severity": "major",
      "title": "A priori sample size / power justification not reported",
      "evidence": [],
      "rationale": "No effect size, target power, or sample-size derivation is stated for N=60. Absence of reporting does not prove the sample size is invalid, but prevents verifying statistical power.",
      "revision_suggestion": "Report the pre-specified sample-size calculation inputs (assumed effect size, alpha, power, attrition allowance) or clarify that the trial is exploratory."
    }
  ],
  "sources": [
    {"source_file": "manuscript.md", "parse_status": "ok"}
  ],
  "uncertainty": []
}
```
