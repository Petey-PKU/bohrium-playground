# Research Library Skills (`pku-efficiency-6`, v3.0)

Open-source Agent Skills for workorder-driven scientific file library management, executable recovery, versioning, archiving, and version-aware, source-linked knowledge base QA.

## Included Skills

| Challenge | Skill Name | Directory | Core Capabilities (v3.0) |
|---|---|---|---|
| `challenge-2bfd9194` | `research-library-steward` | [`challenge-2bfd9194/`](./challenge-2bfd9194/SKILL.md) | 2-command workflow with safe early checkpoint, read-only `/input` audit (4-tuple permissions, symlink confinement, recoverable PDF, budgeted OCR), evidence-backed identity & `separate_documents`, executable `operations[]` & exact output-relative `custom_target_paths`, intent-aware current-version search, disclosure isolation, native `output_contract` projection (incl. closed schemas), 8-gate replay verifier |
| `challenge-80dd5ddc` | `research-kb-grounded-qa` | [`challenge-80dd5ddc/`](./challenge-80dd5ddc/SKILL.md) | 2-command workflow with compact deduplicated `evidence_id` Evidence Bank, shorthand & full draft resolution, real XLSX `<row r>` & CSV physical lines, recoverable PDF & budgeted OCR, decoupled alias routing/abstention, disclosure isolation, `version_decisions` fork resolution, native `output_contract` projection (incl. closed schemas), hard integrity gates + advisory review warnings |

## Zero-Dependency Design
- **Core requirement**: Python 3.9+ standard library only (zero mandatory third-party packages, zero external API keys).
- **Automatic container accelerators**: Dynamically probes and utilizes `fitz` (PyMuPDF), `pypdf`, `pdftotext`, `pdftoppm + tesseract` OCR (under a bounded 120s global `OCRBudget`) when present, with pure-stdlib fallbacks (including built-in OOXML `.docx`/`.xlsx`/`.pptx` XML parsing).

## Reproduce Self-Contained Offline Evaluation (`eval_kit/`, 40 Tests)
Each Skill bundles its own pure-text synthetic fixture generator, expected invariants, scoring guide, and dynamically computed 20-test regression & ablation evaluator (zero hardcoded metrics):

```bash
# Challenge 1 (A01-A20 regressions, 8/8 gates, 3-run determinism, computed ablation)
PYTHONDONTWRITEBYTECODE=1 python3 challenge-2bfd9194/eval_kit/evaluate.py

# Challenge 2 (B01-B20 regressions, all 5 support statuses, 8/8 gates, 3-run determinism, computed ablation)
PYTHONDONTWRITEBYTECODE=1 python3 challenge-80dd5ddc/eval_kit/evaluate.py
```

## License
MIT License — see [`../LICENSE`](../LICENSE).
