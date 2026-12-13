# Research Library Skills (`pku-efficiency-6`, v2.0.1)

Open-source Agent Skills for reproducible scientific file library management, repair, versioning, archiving, and version-aware, source-linked knowledge base QA.

## Included Skills

| Challenge | Skill Name | Directory | Core Capabilities (v2.0.1) |
|---|---|---|---|
| `challenge-2bfd9194` | `research-library-steward` | [`challenge-2bfd9194/`](./challenge-2bfd9194/SKILL.md) | Pure read-only Stage-1 audit (4-tuple permissions, `/input` symlink confinement, strict PDF `%%EOF`, SHA-256 cache), 4-entity identity & partial-order administrative version/alias DAG with cycle-free transitive reversal pruning, grounded metadata override checks, single-source-of-truth same-filesystem atomic materialization, disclosure-safe lexical search, 8-gate independent replay verifier |
| `challenge-80dd5ddc` | `research-kb-grounded-qa` | [`challenge-80dd5ddc/`](./challenge-80dd5ddc/SKILL.md) | Coordinate-preserving `raw_text`/`search_text` indexing (`E0001...`), true CSV physical line ranges & XLSX sparse column coords, pure-Python `/Type /Page` PDF mapping & 120s-capped OCR, clean deduplicated 5-pool hybrid retrieval with alias forwarding, programmatic `evidence_id + quote_anchor` builder, strict 8-gate verifier (boundary-safe anchor check, role-isolated scientific quantity/unit contradiction check, 5-tier status honesty, persisted contract parity) |

## Zero-Dependency Design
- **Core requirement**: Python 3.9+ standard library only (zero mandatory third-party packages, zero external API keys).
- **Automatic container accelerators**: Dynamically probes and utilizes `fitz` (PyMuPDF), `pypdf`, `pdftotext`, `pdftoppm + tesseract` OCR (under a bounded 120s global `OCRBudget`) when present, with pure-stdlib fallbacks (including built-in OOXML `.docx`/`.xlsx`/`.pptx` XML parsing).

## Reproduce Self-Contained Offline Evaluation (`eval_kit/`)
Each Skill bundles its own pure-text synthetic fixture generator, expected invariants, scoring guide, and dynamically computed ablation + 16 negative-control evaluator (zero hardcoded metrics):

```bash
# Challenge 1 (A01-A16 negative controls, 8/8 gates, 3-run determinism, computed ablation)
PYTHONDONTWRITEBYTECODE=1 python3 challenge-2bfd9194/eval_kit/evaluate.py

# Challenge 2 (B01-B16 negative controls, all 5 support statuses, 8/8 gates, 3-run determinism, computed ablation)
PYTHONDONTWRITEBYTECODE=1 python3 challenge-80dd5ddc/eval_kit/evaluate.py
```

## License
MIT License — see [`../LICENSE`](../LICENSE).
