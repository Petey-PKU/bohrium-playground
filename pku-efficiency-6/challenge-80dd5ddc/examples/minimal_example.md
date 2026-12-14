# Minimal End-to-End Example (Illustrative Only — Not a Formal Test Case Output)

This synthetic illustrative walkthrough demonstrates a complete 2-command execution with shorthand `evidence_id` citations, cross-version comparison, CSV table-header units, honest abstention, and native `output_contract` projection.

## 1. Illustrative Input Directory (`/tmp/demo_qa_in`)
```text
/tmp/demo_qa_in/
├── case.json
├── task.md
├── admin_notes.md
├── lab/orion_v1.md              # Exposure time is 20 ms
├── lab/orion_v2.md              # Exposure time is 30 ms (supersedes v1)
└── table.csv                    # region,exposure (ms) -> East,21
```

**`case.json` (illustrative):**
```json
{
  "case_id": "demo-qa-001",
  "questions": [
    {"id": "Q1", "question": "How did exposure time change from v1 to v2?"},
    {"id": "Q2", "question": "What is the East region exposure in table.csv?"},
    {"id": "Q3", "question": "What is the ambient humidity?"}
  ],
  "output_contract": {
    "required": ["case_id", "summary", "responses", "verification"],
    "properties": {
      "case_id": {"type": "string"},
      "summary": {"type": "string"},
      "responses": {"type": "object"},
      "verification": {"type": "object"}
    }
  }
}
```

## 2. Command 1 — Audit, Coordinate Index & Deduplicated Retrieval
```bash
python3 scripts/kb_index_and_retrieve.py --input /tmp/demo_qa_in --work /tmp/demo_qa_work --output /tmp/demo_qa_out
```

## 3. Agent Draft (`/tmp/demo_qa_work/grounded_answers.json`, illustrative)
```json
{
  "answers": [
    {
      "id": "Q1",
      "answer": "Exposure increased from 20 ms (v1) to 30 ms (v2).",
      "evidence": [
        {"id": "E0002", "role": "historical_comparison"},
        {"id": "E0004", "role": "primary_evidence"}
      ]
    },
    {
      "id": "Q2",
      "answer": "East region exposure is 21 ms.",
      "evidence": ["E0006"]
    },
    {
      "id": "Q3",
      "support_status": "insufficient_or_absent",
      "answer": "The supplied library does not report ambient humidity.",
      "missing": "Ambient humidity measurements",
      "searched": ["lab/orion_v1.md", "lab/orion_v2.md", "table.csv"]
    }
  ],
  "contract_field_values": {
    "summary": "Exposure increased 20 ms -> 30 ms; East exposure is 21 ms; humidity absent.",
    "responses": {"Q1": "20 ms -> 30 ms", "Q2": "21 ms", "Q3": "insufficient_or_absent"}
  }
}
```

## 4. Command 2 — Resolve Citations, Project Native Output & Verify
```bash
python3 scripts/verify_and_finalize_qa.py --work /tmp/demo_qa_work --output /tmp/demo_qa_out
```

## 5. Illustrative Final Output (`/tmp/demo_qa_out/result.json`, Excerpt — Illustrative Only)
```json
{
  "case_id": "demo-qa-001",
  "status": "completed",
  "summary": "Exposure increased 20 ms -> 30 ms; East exposure is 21 ms; humidity absent.",
  "responses": {
    "Q1": "20 ms -> 30 ms",
    "Q2": "21 ms",
    "Q3": "insufficient_or_absent"
  },
  "verification": {
    "overall_pass": true,
    "passed_gates": 8,
    "total_gates": 8,
    "verified_citations": 3,
    "total_citations": 3,
    "warnings_count": 0
  }
}
```

Full expanded claim-level citations (with `file_path`, 12-hex `sha256_prefix`, `version_label`, `line_range`/`locator`, and exact `verbatim_quote`) are preserved in `/tmp/demo_qa_out/qa_answers.json` and `/tmp/demo_qa_out/qa_report.md`.
