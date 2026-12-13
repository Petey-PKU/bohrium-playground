# Minimal Invocation Example `[ILLUSTRATIVE EXAMPLE / 最小示意示例 — 非正式测试案例]`

> **Notice**: All documents, questions, coordinates, and outputs below are synthetic illustrative examples demonstrating the v2.0 `evidence_id` QA workflow and 8-gate verification format. They are NOT official benchmark cases or prepared formal answers.

## 1. Sample Multi-Version Library (`/tmp/demo_kb`)
```text
/tmp/demo_kb/
├── case.json                # {"case_id": "demo-qa-001", "questions": [...]}
├── task.md                  # Workorder instructions & version/permission scope
├── admin_notes.md           # "protocol_v2.md supersedes protocol_final_v1.md."
├── protocol_final_v1.md     # L5: "Annealing temperature is 650 °C for 2 h."
├── protocol_v2.md           # L6: "Annealing temperature was revised to 720 °C for 3 h."
└── secret_appendix.txt      # chmod 000 (unreadable permission-denied file)
```

## 2. Exact Invocation Sequence (4-Stage v2.0 Protocol)
```bash
# Stage 1: Read /tmp/demo_kb/case.json and /tmp/demo_kb/task.md completely

# Stage 2: Library audit, 4-tuple permissions, partial-order version DAG, evidence_id index & 5-pool dossier
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py \
  --input /tmp/demo_kb \
  --work /app/work \
  --output /app/output

# Optional on-demand search / document inspection helpers
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py \
  --output /app/output \
  --query "annealing temperature"
python3 /skills/weekly-skill/scripts/kb_index_and_retrieve.py \
  --output /app/output \
  --read-doc protocol_v2.md

# Stage 3: Read /app/work/qa_dossier.md and draft /app/work/grounded_answers.json using evidence_id + quote_anchor

# Stage 4: Programmatically resolve citations, rebuild fresh outputs, and run strict 8-gate audit
python3 /skills/weekly-skill/scripts/verify_and_finalize_qa.py \
  --work /app/work \
  --output /app/output

# Independent third-party replay verification against /tmp/demo_kb
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /tmp/demo_kb

# Run bundled offline verification kit (B01-B10 negative controls + computed ablation)
PYTHONDONTWRITEBYTECODE=1 python3 /skills/weekly-skill/eval_kit/evaluate.py
```

## 3. Stage-3 Draft Input (`/app/work/grounded_answers.json` excerpt — EXAMPLE ONLY)
Notice the agent NEVER manually transcribes `line_range`, `sha256_prefix`, or `version_label` — it references `evidence_id` + `quote_anchor`:
```json
{
  "case_id": "demo-qa-001",
  "answers": [
    {
      "question_id": "Q1",
      "question": "What is the current annealing temperature?",
      "support_status": "supported",
      "answer_summary": "According to canonical protocol_v2.md (v2.0), the current annealing temperature is 720 °C for 3 h (superseding 650 °C in protocol_final_v1.md).",
      "claims": [
        {
          "claim_id": "Q1-C1",
          "claim_text": "Current annealing temperature is 720 °C for 3 h.",
          "support_status": "supported",
          "evidence": [
            {
              "evidence_id": "E0004",
              "citation_role": "primary_evidence",
              "quote_anchor": "Annealing temperature was revised to 720 °C for 3 h."
            },
            {
              "evidence_id": "E0002",
              "citation_role": "historical_comparison",
              "quote_anchor": "Annealing temperature is 650 °C for 2 h."
            }
          ]
        }
      ],
      "uncertainty_and_gaps": {
        "missing_evidence": "",
        "searched_scope": ["protocol_v2.md", "protocol_final_v1.md", "admin_notes.md"],
        "blocked_files": [],
        "recovery_action": ""
      }
    }
  ]
}
```

## 4. Stage-4 Programmatically Resolved Citation (`qa_answers.json` excerpt — EXAMPLE ONLY)
```json
{
  "evidence_id": "E0004",
  "file_path": "protocol_v2.md",
  "sha256_prefix": "a1b2c3d4e5f6",
  "version_label": "v2.0",
  "version_status": "canonical_current",
  "citation_role": "primary_evidence",
  "line_range": "L6-L6",
  "locator": "lines:L6-L6",
  "verbatim_quote": "Annealing temperature was revised to 720 °C for 3 h."
}
```
Notice how a question about `secret_appendix.txt` honestly outputs `support_status: "blocked_by_access_or_format"` with `blocked_files` and `recovery_action`, a question about an older version uses `citation_role: "historical_target"`, and an absent metric honestly outputs `support_status: "insufficient_or_absent"` naming `missing_evidence` and `searched_scope`.
