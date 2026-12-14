# Self-Contained Offline Evaluation Kit (`eval_kit/`, v3.0)

> **Notice**: All fixtures in `eval_kit/` are synthetic local verification cases used to verify script invariants, 20 regressions & negative controls (`A01–A20`), and programmatically computed baseline-vs-skill ablation metrics. They do NOT contain hidden official test cases or prepared formal answers.

## Contents
- `build_fixture.py` — Pure-text Python generator creating synthetic library fixtures (aliases, `FINAL_v3` trap, partial-order branches, ZIP-Slip, out-of-scope symlinks, `chmod 000`/`0600`, truncated PDF, companion tables).
- `expected_invariants.json` — Declarative pass criteria for `A01–A20` regressions and core invariants.
- `scoring_guide.md` — Mapping of verification checks to the competition evaluation dimensions.
- `evaluate.py` — Runs the 2-command `steward_engine.py` -> `finalize_and_verify.py` -> independent `replay_verify.py` pipeline, executes all 20 regressions (`A01–A20`), checks 3-run clean-directory determinism, and computes metrics dynamically from actual output artifacts.

## Run Locally
```bash
PYTHONDONTWRITEBYTECODE=1 python3 eval_kit/evaluate.py
```
