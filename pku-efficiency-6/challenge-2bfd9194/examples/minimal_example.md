# Minimal Invocation Example `[ILLUSTRATIVE EXAMPLE / 最小示意示例 — 非正式测试案例]`

> **Notice**: All files, IDs, decisions, and outputs below are synthetic illustrative examples demonstrating the 4-stage v2.0.1 workflow. They are NOT official benchmark cases.

## 1. Sample Input Tree (`/tmp/demo_lib`)
```text
/tmp/demo_lib/
├── case.json                # {"case_id": "demo-001", "searches": [{"search_id": "S1", "query": "CAT-740"}], "output_contract": {"required_fields": ["case_id", "inventory", "answers"]}}
├── task.md                  # Workorder instructions & rules
├── admin_version_notes.md   # "protocol_v2.md supersedes protocol_FINAL_v1.md."
├── protocol_FINAL_v1.md     # Old version with misleading FINAL filename
├── protocol_v2.md           # Current canonical version (CAT-740 annealing protocol)
└── copy_protocol_v2.md      # Exact SHA-256 byte duplicate of protocol_v2.md
```

## 2. Exact 4-Stage Invocation Sequence
```bash
# Stage 1: Read /tmp/demo_lib/case.json and /tmp/demo_lib/task.md completely

# Stage 2: Pure read-only audit, 4-entity identity & partial-order DAG, early checkpoint
python3 /skills/weekly-skill/scripts/steward_engine.py \
  --input /tmp/demo_lib --work /app/work --output /app/output

# Optional on-demand paginated read or alias-forwarding search
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --read-doc F0002 --offset 0 --max-chars 4000
python3 /skills/weekly-skill/scripts/steward_engine.py --work /app/work --query "CAT-740" --limit 5

# Stage 3: Write /app/work/reviewed_decisions.json (minimal valid example below)

# Stage 4: Single-source-of-truth atomic materialization & 8-gate verification
python3 /skills/weekly-skill/scripts/finalize_and_verify.py \
  --work /app/work --output /app/output

# Independent third-party replay check against /tmp/demo_lib
python3 /app/output/replay_verify.py --output-dir /app/output --input-dir /tmp/demo_lib

# Run self-contained synthetic evaluation kit (A01-A16)
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/eval_kit/evaluate.py
```

## 3. Minimal Valid Stage-3 `/app/work/reviewed_decisions.json` (EXAMPLE ONLY)
```json
{
  "review_completed": true,
  "version_decisions": [],
  "resolved_ambiguities": [],
  "metadata_decisions": {
    "F0002": {
      "instrument_or_source": {
        "value": "Ar/H2 flow",
        "source_file": "protocol_v2.md",
        "source_locator": "L5",
        "evidence_quote": "Annealing under Ar/H2 flow at 740 °C."
      }
    }
  },
  "custom_target_paths": {},
  "contract_field_values": {
    "answers": [
      {"query_id": "S1", "target": "protocol_v2.md", "summary": "Canonical CAT-740 annealing protocol."}
    ]
  },
  "uncertainty_notes": []
}
```
