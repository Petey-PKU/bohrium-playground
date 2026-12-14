# `research-library-steward` (v3.0)

Workorder-driven Agent Skill for scientific research file library auditing, content-hash deduplication, evidence-backed administrative version resolution, executable file recovery, provenance-tagged metadata cataloging, native `output_contract` delivery, and independent 8-gate replay verification.

## Features (v3.0)
- **Zero mandatory dependencies**: Runs offline on Python 3.9+ standard library; auto-detects container PDF/OCR/Office accelerators (`fitz`, `pypdf`, `pdftotext`, `pdftoppm + tesseract`) under a bounded 120s OCR budget, with recoverable PDF extraction and built-in OOXML XML parsing.
- **Native `output_contract` first**: Honors arbitrary case schemas (required fields, nullable types, custom `summary`/`answers`/`recovery_operations`/`verification`, and closed `additionalProperties: false` contracts) without proprietary key deadlocks.
- **Executable recovery & exact path delivery**: Executes requested `operations[]` (`restore`/`copy`/`place`) and `custom_target_paths` to exact safe output-relative paths (preserving spaces and original casing) with source/destination SHA-256 verification, without wiping user-created artifacts.
- **Evidence-backed identity & intent-aware search**: Keeps template-sharing independent reports separate (moderate text similarity surfaced as candidates + `separate_documents` control); forwards current-version queries referencing obsolete filenames so `canonical_current` ranks first.
- **Permission & disclosure hygiene**: Preserves `0600` POSIX modes, detects `chmod 000` even under root, enforces `/input` symlink confinement, and withholds `disclosure_prohibited` raw payloads from public library and metadata outputs.

## Streamlined 2-Command Quickstart
```bash
# Command 1: Read-only audit, identity analysis & safe early checkpoint
python3 scripts/steward_engine.py --input /input --work /app/work --output /app/output

# (Optional) Write /app/work/reviewed_decisions.json with operations, version_decisions,
# custom_target_paths, metadata_decisions, or native contract_field_values.

# Command 2: Execute operations, materialize atomically, project native result.json & verify
python3 scripts/finalize_and_verify.py --work /app/work --output /app/output
```

Independent third-party replay:
```bash
python3 /app/output/replay_verify.py --output-dir /app/output --input-dir /input
```

## Self-Contained Offline Evaluation (`eval_kit/`, A01–A20)
Run all 20 negative controls & real-workorder regressions (`A01–A20`), 8/8 gates, 3-run clean-directory determinism, and computed ablation:
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```

## Directory Layout
- `SKILL.md` — Concise 2-command agent workflow contract
- `scripts/` — `steward_engine.py`, `finalize_and_verify.py`, `replay_verify.py`, `workorder.py`, `library_identity.py`, `lib_common.py`
- `templates/` & `schemas/` — `directory_template.yaml`, `metadata_mapping.json`, `result_schema.json`
- `references/` & `examples/` — `directory_and_version_spec.md`, `exception_recovery_playbook.md`, `minimal_example.md`
- `eval_kit/` — Synthetic fixture generator, invariants, scoring guide, and `A01–A20` evaluator
