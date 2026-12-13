# Self-Contained Synthetic Evaluation Kit (`eval_kit/`) — Challenge 1

> **Notice**: All fixtures in `eval_kit/` are synthetic local verification cases used to verify script invariants, negative controls (`A01–A10`), and programmatically computed baseline-vs-skill ablation metrics. They do NOT contain hidden official test cases or prepared formal answers.

## Included Files
- `build_fixture.py` — Generates a synthetic multi-format research library with real multi-page PDF, truncated PDF (retaining `endobj` without `%%EOF`), fake PDF, OOXML `.docx`/`.xlsx`, scientific-sign pair (`+0.12 mV` vs `-0.12 mV`), partial-order admin notes (`A -> C` & `B -> C`), orphaned obsolete file, ambiguous basename note, alias CSV/XLSX table, `chmod 000` restricted file/dir, broken & out-of-scope symlinks, basename collision, and zip-slip archive.
- `expected_invariants.json` — Declarative pass criteria for `A01–A10` negative controls and core invariants.
- `evaluate.py` — Runs the full Stage 1 -> Stage 3 -> independent `replay_verify.py` pipeline, executes all 10 negative controls (`A01–A10`), checks 3-run deterministic reproducibility (excluding timestamps), and computes baseline-vs-skill metrics dynamically from actual output artifacts (zero hardcoded constants!).
- `scoring_guide.md` — Reusable 16-item rubric self-audit checklist mapped to objective artifact checks.

## Run
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```
