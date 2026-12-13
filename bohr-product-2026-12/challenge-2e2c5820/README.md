# Experiment Feasibility Auditor (`experiment-feasibility-auditor`)

A deterministic-first, verifiable Agent Skill for **Experimental Plan Resource, Arithmetic, Parameter-Domain, and Risk Feasibility Auditing** (`challenge-2e2c5820`).

## Architecture Overview

1. **Stage 1 — Deterministic Audit Engine (`scripts/feasibility_audit_engine.py`)**:
   - Read-only `/input` inventory with SHA-256 hashing, magic-byte sniffing, and multi-format extraction (JSON, CSV/TSV, Markdown/TXT, PDF via `fitz`/`pypdf`/`pdftotext`/pure-Python fallback, and pure-stdlib OOXML `.docx`/`.xlsx`/`.pptx`).
   - Multi-version candidate plan discovery (`v1`/`v2`/`v3` or arbitrary N plans) and contract consolidation (resource, price, booking calendar, sample supply, finite parameter domains, ethics/safety).
   - Exact `Decimal` arithmetic solvers: line-item & total budget reconciliation, booking overlap & procurement/ethics lead-time critical-path analysis, unit-aware sample conservation, unit-normalized finite parameter-domain checks, four-state resource availability matching, and cross-version blocker diffs.
   - Writes an honest early `/app/output/result.json` checkpoint and `/app/work/audit_dossier.md`.
2. **Stage 2 — Grounded Semantic Review + Calculator (`scripts/calc_helper.py`)**:
   - Agent reviews actual primary scientific sources and `/app/work/audit_dossier.md`, verifies prose-only claims/controls/risks/ethics with verbatim quotes, uses `calc_helper.py` for any ad-hoc arithmetic or unit conversion, and writes `/app/work/audit_findings.json`.
3. **Stage 3 — Finalization, 8-Gate Verification & Third-Party Replay (`scripts/finalize_and_verify.py`, `scripts/replay_audit.py`)**:
   - Produces `result.json`, `feasibility_checklist.json/.csv`, `resource_budget_schedule.json`, `version_comparison.json`, `confirmation_and_escalation.json`, `feasibility_report.md`, `audit_log.jsonl`, `SHA256SUMS.txt`, `verification_report.json`, and copies standalone `replay_audit.py` into `/app/output/`.
   - Enforces 8 mandatory gates (`G1`–`G8`), including Absent≠Satisfied, verbatim quote back-link checks against `/input`, `Decimal` arithmetic reconciliation, and verdict/blocker honesty.

## Dependencies & Runtime Compatibility

- **Core**: Python 3.9+ standard library only (zero mandatory third-party packages; runs fully offline).
- **Optional auto-detected container tools**: `fitz` (PyMuPDF), `pypdf`, `pdftotext`, `pdftoppm`, `tesseract` (for scanned PDFs).
- **Skill package constraints**: Pure UTF-8 text files only, well within ≤50 files / ≤500 KB per file / ≤2 MB total, zero symlinks or binaries.

## Package Manifest

- `SKILL.md` — Core Skill definition & 3-step execution protocol
- `SUBMISSION.md` — Challenge submission narrative & local benchmark evidence
- `GITHUB_URL.txt` — Public GitHub repository pointer (+5 bonus)
- `scripts/audit_common.py` — Shared parser, unit converter, contract reader, quote verifier
- `scripts/feasibility_audit_engine.py` — Stage 1 deterministic audit engine
- `scripts/calc_helper.py` — Stage 2 deterministic `Decimal` arithmetic & unit CLI
- `scripts/finalize_and_verify.py` — Stage 3 deliverable builder & 8-gate verifier
- `scripts/replay_audit.py` — Standalone zero-dependency third-party replay verifier
- `templates/seven_domain_checklist.yaml` — Declarative 7-domain, 35-check taxonomy
- `templates/unit_and_compliance_rules.json` — Physical unit & IRB/IACUC/IBC/EHS trigger rules
- `schemas/result_schema.json` — JSON Schema for `result.json`
- `references/feasibility_rubric_and_gates.md` — Detailed domain & 8-gate reference
- `references/exception_and_escalation_playbook.md` — Corrupt/missing/conflicting input playbook
- `examples/minimal_example.md` — Illustrative minimal input/output walkthrough

## Known Boundaries & Limitations

- Does not access external live lab booking APIs, vendor ERP portals, or institutional IRB databases; all resource/price/booking contracts are evaluated strictly as prospective planning inputs.
- Cannot decrypt password-protected PDFs or bypass OS permission denials (`chmod 000`); logs exact error codes and sets `status: "partial"`.
- Cross-currency arithmetic without an explicit FX rate is intentionally blocked rather than silently approximated.
