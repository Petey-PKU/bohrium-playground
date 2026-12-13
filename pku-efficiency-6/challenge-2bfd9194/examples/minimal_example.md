# Minimal Invocation Example `[ILLUSTRATIVE EXAMPLE / 最小示意示例 — 非正式测试案例]`

> **Notice**: All filenames, hashes, and outputs below are synthetic illustrative examples demonstrating the CLI interface and output structure. They are NOT official benchmark cases or prepared formal answers.

## 1. Sample Input Layout (`/tmp/demo_input`)
```text
/tmp/demo_input/
├── case.json                   # {"case_id": "demo-lib-001", "output_contract": {"required_fields": ["inventory", "version_lineage", "exceptions"]}}
├── task.md                     # Library repair workorder
├── admin_version_notes.md      # "report_v2.md supersedes report_final_old.md; backup_copy.md is an alias."
├── report_final_old.md         # Internal header: Version: v1.0, Date: 2025-03-01
├── report_v2.md                # Internal header: Version: v2.0, Date: 2025-06-15
├── backup_copy.md              # Exact SHA-256 duplicate of report_v2.md
└── broken_scan.pdf             # Truncated corrupt PDF (missing %%EOF)
```

## 2. Exact Invocation Sequence
```bash
SKILL_DIR=/skills/weekly-skill

# Stage 1: Deterministic read-only inventory, metadata, dedup, version DAG & materialization
python3 "$SKILL_DIR/scripts/steward_engine.py" \
  --input /tmp/demo_input \
  --work /app/work \
  --output /app/output

# Stage 2: Read /app/work/llm_review_digest.md (and /input/task.md)
# Optionally write /app/work/llm_overrides.json for nuanced semantic adjudications

# Stage 3: Finalize contract-complete result.json and run 8-gate deterministic verifier
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /app/work \
  --output /app/output

# Independent third-party replay check inside /app/output
python3 /app/output/replay_verify.py --output-dir /app/output
```

## 3. Illustrative Output (`result.json` excerpt — EXAMPLE ONLY)
```json
{
  "case_id": "demo-lib-001",
  "status": "partial",
  "stage": "stage3_finalized_and_verified",
  "summary": {
    "total_discovered": 5,
    "accounting": {
      "total_discovered": 5,
      "ingested": 3,
      "deduplicated_alias": 1,
      "quarantined": 1,
      "skipped_with_reason": 0,
      "conservation_holds": true
    },
    "families_count": 3,
    "exact_duplicate_groups": 1,
    "exceptions_count": 1
  },
  "verification": {
    "overall_pass": true,
    "passed_gates": 8,
    "total_gates": 8
  }
}
```
Notice how `report_v2.md` is correctly ranked `canonical_current` over `report_final_old.md` (emitting `WARN_FILENAME_CONTRADICTS_CONTENT`), `backup_copy.md` is deduplicated via SHA-256 alias pointer, `broken_scan.pdf` is quarantined with `ERR_CORRUPT_FILE`, and `status` is honestly reported as `"partial"` because of the corrupt file.
