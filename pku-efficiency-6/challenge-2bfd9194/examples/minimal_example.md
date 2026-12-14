# Minimal End-to-End Example (Illustrative Only — Not a Formal Test Case Output)

This synthetic illustrative walkthrough shows a complete 2-command execution from input workorder to verified native `result.json` output.

## 1. Illustrative Input Directory (`/tmp/demo_in`)
```text
/tmp/demo_in/
├── case.json
├── task.md
├── admin_notes.md
├── lab/orion_v1.md
├── lab/orion_v2.md
└── mirror/renamed.md            # byte-identical copy of lab/orion_v2.md
```

**`case.json` (illustrative):**
```json
{
  "case_id": "demo-library-001",
  "searches": [{"id": "S1", "query": "Locate current version for orion_v1.md"}],
  "output_contract": {
    "required": ["case_id", "summary", "recovery_operations", "verification"],
    "properties": {
      "case_id": {"type": "string"},
      "summary": {"type": "string"},
      "recovery_operations": {"type": "array"},
      "verification": {"type": "object"}
    },
    "required_files": ["restored/Orion.md"]
  }
}
```

**`task.md` (illustrative):**
```markdown
- Recover mirror/renamed.md to restored/Orion.md
```

## 2. Command 1 — Audit & Early Checkpoint
```bash
python3 scripts/steward_engine.py --input /tmp/demo_in --work /tmp/demo_work --output /tmp/demo_out
```

## 3. Agent Decisions (`/tmp/demo_work/reviewed_decisions.json`, illustrative)
```json
{
  "operations": [
    {"action": "restore", "source": "mirror/renamed.md", "destination": "restored/Orion.md"}
  ],
  "contract_field_values": {
    "summary": "Archived Orion library (v2 canonical, v1 preserved in versions_archive, renamed.md aliased) and restored mirror/renamed.md to restored/Orion.md."
  }
}
```

## 4. Command 2 — Execute Operations, Finalize & Verify
```bash
python3 scripts/finalize_and_verify.py --work /tmp/demo_work --output /tmp/demo_out
```

## 5. Illustrative Final Output (`/tmp/demo_out/result.json`, Excerpt — Illustrative Only)
```json
{
  "case_id": "demo-library-001",
  "status": "completed",
  "summary": "Archived Orion library (v2 canonical, v1 preserved in versions_archive, renamed.md aliased) and restored mirror/renamed.md to restored/Orion.md.",
  "recovery_operations": [
    {
      "operation_id": "OP-EXEC-01",
      "action": "restore",
      "source_file_id": "F0004",
      "source_rel_path": "mirror/renamed.md",
      "destination_rel_path": "restored/Orion.md",
      "hash_verified": true,
      "status": "completed"
    }
  ],
  "verification": {
    "overall_pass": true,
    "passed_gates": 8,
    "total_gates": 8
  }
}
```

And `/tmp/demo_out/search_results.json` resolves `S1` (`Locate current version for orion_v1.md`) with `lab/orion_v2.md` (`canonical_current`) at rank #1 and `forwarded_from_superseded: ["lab/orion_v1.md"]`.
