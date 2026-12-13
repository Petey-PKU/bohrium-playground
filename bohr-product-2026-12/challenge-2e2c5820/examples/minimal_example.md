# Minimal Illustrative Usage Example

> **IMPORTANT**: Everything below is a **minimal illustrative example** solely to demonstrate the interface, invocation workflow, and output format. It is NOT an official test case or formal evaluation output.

## 1. Illustrative Input Layout (`/tmp/demo_case/input/`)

`case.json` (minimal excerpt):
```json
{
  "case_id": "demo-versioned-feasibility-001",
  "output_contract": {
    "required_fields": ["case_id", "overall_verdict", "recommended_plan_id", "plan_audits", "version_comparison"]
  },
  "budget_cap": "10000",
  "currency": "CNY",
  "deadline_days": 20,
  "resources": [
    {"name": "HPLC-MS", "status": "available", "hourly_rate": "300"},
    {"name": "Cryo-TEM", "status": "unavailable"},
    {"name": "Kit-Alpha", "status": "procurement_needed", "unit_price": "1200", "lead_time_days": 10}
  ],
  "existing_bookings": [
    {"equipment": "HPLC-MS", "start": "2026-12-20T09:00", "end": "2026-12-20T17:00", "owner": "Lab-B"}
  ],
  "parameter_domains": {
    "reaction_temp": {"min": "20", "max": "80", "unit": "C"}
  },
  "sample_supply": {"available": "24", "unit": "mL"},
  "candidate_plans": [
    {
      "plan_id": "plan_v1",
      "version": "v1",
      "hypothesis": "Catalyst X improves yield >15% at 95 C.",
      "controls": "Vehicle control + positive control included.",
      "resources_required": ["HPLC-MS", "Cryo-TEM"],
      "cost_items": [{"name": "HPLC-MS", "qty": 10, "unit_price": 300}],
      "parameters": {"reaction_temp": {"value": "95", "unit": "C"}},
      "bookings": [{"equipment": "HPLC-MS", "start": "2026-12-20T10:00", "end": "2026-12-20T14:00"}],
      "samples": {"groups": 4, "replicates": 6, "per_sample_amount": "1.5", "unit": "mL"}
    },
    {
      "plan_id": "plan_v2",
      "version": "v2",
      "hypothesis": "Catalyst X improves yield >15% at 65 C.",
      "controls": "Vehicle control + positive control included in sample count.",
      "resources_required": ["HPLC-MS", "Kit-Alpha"],
      "cost_items": [
        {"name": "HPLC-MS", "qty": 10, "unit_price": 300},
        {"name": "Kit-Alpha", "qty": 3, "unit_price": 1200}
      ],
      "declared_total_cost": "6600",
      "parameters": {"reaction_temp": {"value": "338.15", "unit": "K"}},
      "steps": [{"step_id": "S1", "resource": "Kit-Alpha", "start_day": 12, "end_day": 18, "equipment_hours": 10}],
      "bookings": [{"equipment": "HPLC-MS", "start": "2026-12-21T09:00", "end": "2026-12-21T15:00"}],
      "samples": {"groups": 4, "replicates": 5, "per_sample_amount": "1.0", "attrition_rate": "0.1", "unit": "mL"},
      "risks": "If HPLC drifts >2%, re-run calibration standard and escalate to core manager.",
      "ethics": {"status": "non-biological inorganic synthesis, EHS SOP signed"}
    }
  ]
}
```

## 2. Invocation (3 Steps)

```bash
SKILL_DIR=/skills/weekly-skill

# Step 1: Deterministic audit engine & early checkpoint
python3 "$SKILL_DIR/scripts/feasibility_audit_engine.py" \
  --input /tmp/demo_case/input \
  --work /tmp/demo_case/work \
  --output /tmp/demo_case/output

# Step 2 (Optional calc verification + write /tmp/demo_case/work/audit_findings.json)
python3 "$SKILL_DIR/scripts/calc_helper.py" convert 338.15 K C

# Step 3: Finalize deliverables & run 8-gate + third-party replay verification
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /tmp/demo_case/work \
  --output /tmp/demo_case/output

python3 /tmp/demo_case/output/replay_audit.py \
  --output-dir /tmp/demo_case/output \
  --input-dir /tmp/demo_case/input
```

## 3. Illustrative Output Summary (Example Only)

- `plan_v1`: `infeasible` (`redesign_required`) — caught 4 deterministic hard blockers:
  1. `RESOURCE_UNAVAILABLE`: `Cryo-TEM` is unavailable.
  2. `BOOKING_CONFLICT_OVERLAP`: `HPLC-MS` slot `10:00–14:00` overlaps Lab-B reservation `09:00–17:00`.
  3. `PARAMETER_OUT_OF_DOMAIN`: `reaction_temp = 95 C` exceeds allowed `[20, 80] C`.
  4. `SAMPLE_SHORTFALL`: `4 * 6 * 1.5 = 36 mL` exceeds available `24 mL`.
- `plan_v2`: `conditionally_feasible` (`proceed_after_conditions`) — `338.15 K -> 65 C` verified in `[20, 80] C`; budget `6600 <= 10000 CNY`; `22 mL <= 24 mL`; step starts Day 12 >= 10-day procurement lead time; only requires confirming `Kit-Alpha` procurement arrival before Day 12.
- `verification_report.json`: `overall_pass: true (8/8 gates)` and `replay_audit.py`: `replay_pass: true`.
