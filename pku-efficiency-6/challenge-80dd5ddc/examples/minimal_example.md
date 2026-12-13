# Minimal Invocation Example `[ILLUSTRATIVE EXAMPLE / 最小示意示例 — 非正式测试案例]`

> **Notice**: All documents, questions, coordinates, and outputs below are synthetic illustrative examples demonstrating the QA workflow and citation verification format. They are NOT official benchmark cases or prepared formal answers.

## 1. Sample Multi-Version Library (`/tmp/demo_kb`)
```text
/tmp/demo_kb/
├── case.json                # {"case_id": "demo-qa-001", "questions": [...]}
├── admin_notes.md           # "protocol_v2.md supersedes protocol_final_v1.md."
├── protocol_final_v1.md     # L5: "Annealing temperature is 650 °C for 2 h."
├── protocol_v2.md           # L6: "Annealing temperature was revised to 720 °C for 3 h."
└── secret_appendix.txt      # chmod 000 (unreadable permission-denied file)
```

## 2. Exact Invocation Sequence
```bash
SKILL_DIR=/skills/weekly-skill

# Stage 1: Library audit, dedup, 4-signal version DAG, coordinate index & retrieval dossier
python3 "$SKILL_DIR/scripts/kb_index_and_retrieve.py" \
  --input /tmp/demo_kb \
  --work /app/work \
  --output /app/output

# Optional ad-hoc targeted retrieval query
python3 "$SKILL_DIR/scripts/kb_index_and_retrieve.py" \
  --output /app/output \
  --query "annealing temperature"

# Stage 2: Read /app/work/qa_dossier.md and write /app/work/grounded_answers.json

# Stage 3: Finalize answers, render qa_report.md, and run 8-gate back-link verifier
python3 "$SKILL_DIR/scripts/verify_and_finalize_qa.py" \
  --work /app/work \
  --output /app/output

# Independent third-party replay verification
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /tmp/demo_kb
```

## 3. Illustrative Verified Output (`qa_answers.json` excerpt — EXAMPLE ONLY)
```json
{
  "question_id": "Q1",
  "question": "What is the current annealing temperature?",
  "support_status": "supported",
  "answer_summary": "According to canonical protocol_v2.md (v2.0, lines L6-L6), the current annealing temperature is 720 °C for 3 h (superseding 650 °C in obsolete protocol_final_v1.md).",
  "claims": [
    {
      "claim_id": "Q1-C1",
      "claim_text": "Current annealing temperature is 720 °C for 3 h.",
      "support_status": "supported",
      "citations": [
        {
          "file_path": "protocol_v2.md",
          "version_label": "v2.0",
          "version_status": "canonical_current",
          "citation_role": "primary_evidence",
          "line_range": "L6-L6",
          "locator": "paragraph:2, lines:L6-L6",
          "verbatim_quote": "Annealing temperature was revised to 720 °C for 3 h."
        }
      ]
    }
  ]
}
```
Notice how a question about `secret_appendix.txt` would honestly output `support_status: "blocked_by_access_or_format"`, while a question about a metric absent from all files would honestly output `support_status: "insufficient_or_absent"` naming the missing field and searched files.
