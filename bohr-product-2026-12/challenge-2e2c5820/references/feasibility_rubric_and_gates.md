# Feasibility Audit Rubric, Arithmetic Formulas & 8-Gate Specification

## 1. Seven Mandatory Constraint Domains

Every candidate plan version (`v1`, `v2`, `v3`, ...) MUST be audited across all 7 domains:

1. **`hypotheses_and_variables` (假设与变量)**: Testable hypothesis, independent/dependent/confounding variables with units, quantitative readout thresholds, literature grounding, internal consistency across sections.
2. **`controls` (对照组)**: Positive/negative/vehicle/baseline controls, randomization/blinding/batch balance, biological vs technical replicates, and whether control arms are actually included in sample/reagent/budget totals.
3. **`equipment_and_materials` (设备与材料)**: Exact model/accuracy/resolution/accessory compatibility, four-state availability (`available` / `outsourceable` / `procurement_needed` / `unavailable` / `unverified_missing_spec`), reagent grade/lot constraints, procurement lead times, calibration/cold-chain status.
4. **`timeline_cost_and_samples` (时间成本与样本)**:
   - Budget: `sum(qty * unit_price) + flat_fees + overhead <= budget_cap` (using `Decimal`, catching plan arithmetic errors and currency mismatches).
   - Schedule & Booking: step decomposition (`equipment_hours`, `hands_on_hours`, `wait_hours`, `turnaround_hours`), zero interval overlap with `existing_bookings`, procurement/ethics lead-time gating (`start_day >= lead_time_days`), `critical_path_days <= deadline_days`.
   - Samples: `groups * conditions * replicates * timepoints * per_sample_amount * (1 + attrition_rate) <= available_supply` after exact unit normalization.
5. **`parameter_domains` (参数范围)**: Every quantitative parameter checked against explicit finite intervals `[min, max]` or discrete allowed sets after unit conversion; tolerances grounded in instrument precision or primary literature.
6. **`risks_and_contingencies` (风险与异常)**: Concrete fallback paths for instrument failure/booking loss, lot variability, sample shortfall, out-of-range aborts, and explicit human-escalation checkpoints.
7. **`ethics_and_safety` (伦理与安全)**: Identification of human (IRB), animal (IACUC), biosafety (IBC/BSL-2/3), hazardous/controlled chemicals/physical hazards (EHS), and personal data (DPO) triggers, required approval tier, materials, lead time, and pre-start gating.

## 2. Prospective Planning Boundary

Organizer-provided resource lists, price catalogs, booking calendars, and compliance contracts are **prospective planning constraints**. Reports MUST NOT claim they represent live institutional inventory, executed vendor quotes, completed regulatory approvals, or measured future experimental responses.

## 3. Eight Deterministic Verification Gates (`G1`–`G8`)

| Gate | Name | What It Blocks |
|---|---|---|
| `G1` | `artifacts_complete` | Missing or zero-byte deliverables in `/app/output/` |
| `G2` | `seven_domain_coverage` | Any candidate plan missing any of the 7 mandatory domains or using invalid statuses |
| `G3` | `anti_assumption_absent_ne_satisfied` | Any domain marked `pass` without grounded `source_file` + `verbatim_quote` or with non-empty `missing_items` |
| `G4` | `verbatim_evidence_backlink` | Any cited `verbatim_quote` not found verbatim (whitespace-normalized) inside its cited `/input` file |
| `G5` | `decimal_arithmetic_reconciliation` | Any mismatch between line-item `qty * unit_price`, subtotal sum, overhead, total, or `cap - total` |
| `G6` | `verdict_and_honesty_consistency` | Marking `feasible` with blockers/missing info, masking hard blockers as `conditionally_feasible`, empty condition lists, or `status: completed` despite unreadable input files |
| `G7` | `prospective_boundary_and_provenance` | Missing `prospective_boundary_notice` or invalid `provenance_type` |
| `G8` | `output_contract_compliance` | Missing `case_id`, core fields, or dynamic `/input/case.json` `output_contract` fields |
