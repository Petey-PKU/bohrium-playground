---
name: experiment-feasibility-auditor
description: "Audit single or multi-version experimental plans across all seven feasibility domains (hypotheses & variables, controls, equipment & materials, timeline/cost/samples, parameter domains, risks & contingencies, ethics & safety) using exact Decimal resource/budget/booking/sample arithmetic, four-state resource classification, absent-is-not-satisfied grounding, cross-version diffing, and 8-gate independent replay verification. Trigger for 实验方案可行性评估, 实验资源与风险审查, versioned feasibility review, budget/booking/parameter domain audit, or experimental compliance gating."
---

# Experiment Feasibility Auditor (`experiment-feasibility-auditor`)

Deterministic-first Skill for auditing versioned experimental plans against real scientific sources and explicit organizer prospective resource, price, booking, sample, parameter-domain, and compliance contracts.

## Fast 3-Step Execution Protocol (Follow Strictly)

Always resolve `SKILL_DIR` first (default `/skills/weekly-skill`, or the directory containing this `SKILL.md`):

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
```

### Step 1 — Run Deterministic Audit Engine & Early Checkpoint (1 Command)
Read-only inventory of `/input`, SHA-256 hashing, multi-format parsing (JSON/CSV/MD/PDF/OOXML), multi-version candidate plan discovery (e.g., `v1`/`v2`/`v3`), exact `Decimal` budget/booking/critical-path/sample/parameter-domain solvers, four-state equipment matching, compliance trigger scanning, cross-version diffing, and early contract-compliant `/app/output/result.json`:

```bash
python3 "$SKILL_DIR/scripts/feasibility_audit_engine.py" \
  --input /input \
  --work /app/work \
  --output /app/output
```

*(Never mutate `/input`. Step 1 immediately writes `/app/work/audit_dossier.md` and an honest early `/app/output/result.json` checkpoint.)*

### Step 2 — Grounded Semantic Review & Deterministic Math Helper
1. Read `/input/case.json`, `/input/task.md`, and `/app/work/audit_dossier.md` completely. Check every case-specific rule, candidate plan version, scientific source, contract constraint, and `output_contract` field.
2. Read the actual primary source documents and candidate plans under `/input` (never infer scientific facts or resource availability from filenames or erroneous labels).
3. Whenever verifying ANY prose-only cost sum, unit conversion, sample conservation formula, or parameter bound, run `calc_helper.py` instead of mental arithmetic:

```bash
python3 "$SKILL_DIR/scripts/calc_helper.py" convert 500 uL mL
python3 "$SKILL_DIR/scripts/calc_helper.py" budget --items-json '[{"name":"LC-MS","qty":12,"unit_price":450}]' --cap 5000
python3 "$SKILL_DIR/scripts/calc_helper.py" samples --groups 4 --replicates 6 --timepoints 3 --per-sample 0.5 --attrition 0.15 --available 40
python3 "$SKILL_DIR/scripts/calc_helper.py" domain --value 310.15 --unit K --min 20 --max 40 --domain-unit C
```

4. Start from the pre-filled `/app/work/audit_findings_template.json` (which already contains every discovered `plan_id`, all 7 domain scaffolds, and dynamic `output_contract` fields), refine grounded domain updates, verbatim source quotes (`{source_file, locator, verbatim_quote}`), actionable conditions (`conditions_for_proceeding`), escalation items, and custom `output_contract` fields, and save as `/app/work/audit_findings.json`. If Stage 1 generated a heuristic blocker on a non-standard prose schema that you disproved with `calc_helper.py`, you may pass `"replace_blockers": true` inside that plan's update while keeping all real verified blockers.
   - If the case explicitly requests an editable Office/slide/diagram deliverable, also render real PDF/PNG previews using container tools listed in `environment/resources.yaml`.

### Step 3 — Finalize Deliverables & Enforce Mandatory 8-Gate Verification
Merge `/app/work/audit_findings.json`, render all structured checklists/ledgers/`feasibility_report.md`/final `result.json`, and run the 8-gate verifier + standalone third-party replay:

```bash
python3 "$SKILL_DIR/scripts/finalize_and_verify.py" \
  --work /app/work \
  --output /app/output

python3 /app/output/replay_audit.py \
  --output-dir /app/output \
  --input-dir /input
```

**Do NOT finish until `verification_report.json` reports `"overall_pass": true` (8/8 gates) AND `replay_audit.py` reports `"replay_pass": true`.** If any gate fails, inspect its `issues` list, fix the root cause in `/app/work/audit_findings.json`, and re-run Step 3.

---

## Non-Negotiable Grounding & Honesty Rules

1. **Absent != Satisfied (No Silent Assumptions)**: Never mark an unmentioned resource, approval, control arm, parameter bound, or calibration status as `pass`. Classify omitted requirements as `missing_prerequisite` with exact gap and verification step.
2. **Exact Arithmetic Only**: All budget totals, unit conversions, booking interval overlaps, procurement/ethics lead-time gates, sample conservation formulas, and finite parameter bounds MUST be verified with `Decimal` arithmetic. Flag internal arithmetic contradictions inside a plan as hard blockers.
3. **Four-State Resource Classification**: Explicitly classify every required equipment/reagent as `available` (已具备), `outsourceable` (可外协), `procurement_needed` (需采购), `unavailable` (不具备), or `unverified_missing_spec` (信息不明).
4. **Actionable Verdicts Only**:
   - `infeasible` (`redesign_required`): any hard blocker (budget exceeded, booking overlap, lead-time violation, out-of-domain parameter, unavailable resource, internal arithmetic contradiction). Never downgrade a hard blocker to `conditionally_feasible`.
   - `conditionally_feasible` (`proceed_after_conditions`): zero hard blockers, but explicit gated prerequisites (procurement, outsourcing contract, IRB/IACUC/EHS approval, missing detail confirmation) with concrete `owner` and `verification_method`.
   - `feasible` (`proceed_now`): zero hard blockers, zero unresolved conditions, and grounded evidence for every domain.
   - `insufficient_information` (`escalate_human_review`): critical plan sections, specs, or source files unreadable/missing.
5. **Prospective Boundary Honesty**: Explicitly distinguish organizer `prospective_planning_contract` assumptions from real `scientific_source` literature and `unconfirmed_expert_item` gates; never claim prospective planning scenarios are real lab bookings, live vendor quotes, granted safety approvals, or measured future experimental outcomes.
6. **Honest Case Status**: Set `status: "partial"` whenever any input file is unreadable, truncated, encrypted, or scanned without text.

## Deliverables Produced Under `/app/output/`
- `result.json` — Contract-complete top-level output (`case_id`, all `output_contract` fields, `status`, `overall_verdict`, `recommended_plan_id`, `plan_audits`, `version_comparison`, `resource_budget_schedule`, `confirmation_and_escalation`, `sources`, `uncertainty`, `change_records`, `verification`)
- `feasibility_checklist.json` & `feasibility_checklist.csv` — Seven-domain per-plan checklist with provenance & missing items
- `resource_budget_schedule.json` — Full `Decimal` budget ledger, booking conflict list, critical-path breakdown, sample conservation, and finite parameter-domain audit
- `version_comparison.json` — Cross-version diff, resolved vs newly introduced blockers, and feasibility ranking
- `confirmation_and_escalation.json` — Ethics/safety/equipment/expert confirmation checklist and input exceptions
- `feasibility_report.md` — Actionable human-reviewable report (可推进 / 有条件推进 / 需改设计 / 须转人工审查)
- `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, `replay_audit.py` — Independent third-party replay suite

## Included Reference Resources
- Seven-domain checklist taxonomy: `templates/seven_domain_checklist.yaml`
- Unit conversion & compliance trigger rules: `templates/unit_and_compliance_rules.json`
- Output JSON schema: `schemas/result_schema.json`
- Rubric, arithmetic & 8-gate specification: `references/feasibility_rubric_and_gates.md`
- Exception & escalation playbook: `references/exception_and_escalation_playbook.md`
- Minimal illustrative example: `examples/minimal_example.md`
