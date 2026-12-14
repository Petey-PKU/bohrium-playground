# `research-kb-grounded-qa` (v3.0)

Deterministic-first Agent Skill for multi-file, multi-version scientific knowledge base auditing, coordinate-preserving `evidence_id` indexing, deduplicated 5-pool alias-forwarding retrieval, programmatic verbatim citation assembly, native `output_contract` delivery, and honest 5-tier uncertainty/abstention.

## Features (v3.0)
- **Zero mandatory dependencies**: Runs offline on Python 3.9+ standard library; auto-detects container PDF/OCR/Office tools (`fitz`, `pypdf`, `pdftotext`, `pdftoppm + tesseract`) under a bounded 120s OCR budget, with recoverable PDF extraction and built-in OOXML XML parsing (real XLSX `<row r>` & sparse columns, CSV physical line ranges).
- **Native `output_contract` first**: Honors arbitrary case schemas (`summary: string`, `responses: object`, `verification: object`, nullable fields, and closed `additionalProperties: false` schemas) via `contract_field_values` or `native_result`, with zero protected-key deadlocks.
- **Compact deduplicated dossier & shorthand drafts**: Prints every retrieved `evidence_id` once in a deduplicated Evidence Bank (~35–50% smaller context); accepts shorthand `evidence: ["E0012"]`, `{"id": "E0008", "role": "historical"}`, ID-keyed answer dicts, or full atomic `claims[]`, auto-generating missing `claim_id` and resolving authoritative coordinates, hashes, and verbatim quotes programmatically.
- **Principled verification (hard blockers vs advisory warnings)**: Hard gates enforce verbatim back-links, exact coordinates, SHA-256 integrity, disclosure isolation, superseded-as-primary hygiene, 5-tier status honesty, and native contract conformance — while heuristic quantity/unit checks and historical phrasing variations emit actionable `warnings[]` instead of falsely blocking valid cross-version comparisons or table-header units.
- **Decoupled alias routing & disclosure isolation**: Alias forwarding improves cross-lingual/renamed-file recall without suppressing `low_evidence` abstention alerts; `authorized_for_disclosure=false` files never expose raw text in `evidence_index.json` or CSV outputs.

## Streamlined 2-Command Quickstart
```bash
# Command 1: Read-only audit, evidence_id coordinate index & deduplicated 5-pool retrieval
python3 scripts/kb_index_and_retrieve.py --input /input --work /app/work --output /app/output

# Write /app/work/grounded_answers.json citing evidence_id (shorthand or full claims[])

# Command 2: Resolve citations, project native result.json & run integrated 8-gate verification
python3 scripts/verify_and_finalize_qa.py --work /app/work --output /app/output
```

Independent third-party replay:
```bash
python3 /app/output/replay_qa.py --output-dir /app/output --input-dir /input
```

## Self-Contained Offline Evaluation (`eval_kit/`, B01–B20)
Run all 20 negative controls & real-workorder regressions (`B01–B20`), all 5 support statuses, 8/8 gates, 3-run clean-directory determinism, and computed ablation:
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```

## Directory Layout
- `SKILL.md` — Concise 2-command agent workflow contract
- `scripts/` — `kb_index_and_retrieve.py`, `verify_and_finalize_qa.py`, `replay_qa.py`, `kb_common.py`
- `templates/` & `schemas/` — `qa_answer_template.json`, `retrieval_config.json`, `qa_result_schema.json`
- `references/` & `examples/` — `citation_and_abstention_spec.md`, `exception_recovery_playbook.md`, `minimal_example.md`
- `eval_kit/` — Synthetic fixture generator, invariants, scoring guide, and `B01–B20` evaluator
